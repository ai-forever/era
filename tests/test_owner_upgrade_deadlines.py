"""Stopped-owner upgrades must preserve task deadlines and the pinned history."""

import json
from unittest.mock import patch

import pytest

from era.foundation.runtime_io import digest, write_json
from era.hosts import owner_upgrade
from era.storage.owner_upgrade import _deadlines, _exact_deadlines
from era._version import __version__

from . import test_postgres_storage

cluster = test_postgres_storage.cluster


@pytest.mark.parametrize("policy", ["original_client_deadlines", "stored_deadline_evidence"])
def test_stopped_owner_validates_deadlines_before_repinning(tmp_path, monkeypatch, policy):
    release = "fixture"
    monkeypatch.setitem(owner_upgrade.POSTGRES_UPGRADES, release, policy)
    exact = policy == "stored_deadline_evidence"
    previous = tmp_path / "previous"
    previous.mkdir()
    (previous / "_version.py").write_text(f'__version__ = "{release}"\n', encoding="utf-8")
    old = owner_upgrade._previous_hash(previous)
    root = tmp_path / "owner"
    learning = root / "learning"
    learning.mkdir(parents=True)
    owner, marker = root / "owner-session.json", learning / "owner-learning.json"
    binding = {"namespace": "scope", "learning_root": str(learning), "source_sha256": old}
    write_json(
        owner,
        dict(binding, schema="era-standalone-session-v1", data_root=str(root), runtime_root=str(root / "runtime"), journal_root=str(root / "journals")),
    )
    write_json(marker, dict(binding, schema="era-owner-learning-root-v1", database=str(learning / "era.db"), learning=True, frozen=False))
    plan = root / "owner-upgrade.json"
    prior = {"from": "a" * 64, "to": old, "namespace": "scope", "requests_sha256": digest([])}
    if exact:
        write_json(plan, prior)
    original = [p.read_bytes() for p in (owner, marker)]
    with patch.object(owner_upgrade, "check_or_upgrade") as check:
        args = (root, "scope", previous, [])
        check.side_effect = ValueError("unconfirmed_deadline")
        with pytest.raises(ValueError, match="unconfirmed_deadline"):
            owner_upgrade.upgrade(*args, apply=True)
        check.assert_called_once_with(root, "scope", [], exact=exact)
        assert [p.read_bytes() for p in (owner, marker)] == original
        assert (json.loads(plan.read_bytes()) if plan.exists() else None) == (prior if exact else None)
        check.side_effect = None
        check.return_value = {}
        assert owner_upgrade.upgrade(*args)["status"] == "checked"
        assert [p.read_bytes() for p in (owner, marker)] == original
        assert owner_upgrade.upgrade(*args, apply=True)["status"] == "applied"
        check.assert_called_with(root, "scope", [], apply=True, exact=exact)
        check.reset_mock()
        assert owner_upgrade.upgrade(*args, apply=True)["status"] == "already_applied"
        check.assert_not_called()
    assert {json.loads(p.read_bytes())["source_sha256"] for p in (owner, marker)} == {owner_upgrade.source_hash()}
    if exact:
        assert json.loads((root / "owner-upgrade-history" / (digest(prior) + ".json")).read_bytes()) == prior


@pytest.mark.parametrize("releases", [("unknown",), (__version__,), ("first", "second")])
def test_unknown_or_ambiguous_previous_version_is_rejected(tmp_path, releases):
    (tmp_path / "_version.py").write_text("".join(f'__version__ = "{v}"\n' for v in releases), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported_previous_release"):
        owner_upgrade._previous_version(tmp_path)


def test_postgres_mixed_history_validates_opening_and_legacy_deadlines(cluster):
    """An upgrade chain may contain old REAL evidence and new exact opening events."""
    conn = cluster
    deadline = 1800000000.375
    request = {"text": "source"}
    request_hash = digest(request)
    event = {"request": request, "request_hash": request_hash, "deadline": deadline}
    conn.execute("BEGIN")
    try:
        conn.execute("ALTER TABLE events RENAME TO core_events")
        conn.execute("CREATE TABLE events (session_id text, task_key text, kind text, body text, seq bigint GENERATED ALWAYS AS IDENTITY)")
        conn.execute("CREATE TABLE journal_meta (key text, value text)")
        conn.execute("CREATE TABLE standalone_task_limits (session_id text, task_key text, deadline real, request_hash text)")
        conn.execute("INSERT INTO standalone_task_limits VALUES ('s','old',?,?)", (deadline, request_hash))
        with pytest.raises(ValueError, match="original_deadline_and_request_hash_required"):
            _deadlines(conn, [])
        row = dict(session_id="s", task_key="old", deadline=deadline, request_hash=request_hash)
        with pytest.raises(ValueError, match="original_deadline_inconsistent"):
            _deadlines(conn, [dict(row, deadline=deadline + 1000)])
        _, _, stored, original = _deadlines(conn, [row])[0]
        assert stored != original == deadline
        with pytest.raises(ValueError, match="exact_deadline_type_required"):
            _exact_deadlines(conn, [])
        conn.execute("ALTER TABLE standalone_task_limits ALTER COLUMN deadline TYPE DOUBLE PRECISION")
        conn.execute("UPDATE standalone_task_limits SET deadline=?", (deadline,))
        conn.execute("INSERT INTO standalone_task_limits VALUES ('s','new',?,?)", (deadline, request_hash))
        conn.execute("INSERT INTO events VALUES ('s','new','task_opening',?)", (json.dumps(event),))
        with pytest.raises(ValueError, match="exact_deadline_evidence_missing"):
            _exact_deadlines(conn, [])
        conn.execute("INSERT INTO journal_meta VALUES (?,?)", ("legacy_deadline:" + digest(["s", "old"]), json.dumps(dict(stored=stored, original=original))))
        assert _exact_deadlines(conn, []) == [("s", key, deadline, deadline) for key in ("new", "old")]
        for key, reason in (("old", "exact_deadline_evidence_missing"), ("new", "task_opening_evidence_mismatch")):
            conn.execute("UPDATE standalone_task_limits SET deadline=? WHERE task_key=?", (deadline + 0.001, key))
            with pytest.raises(ValueError, match=reason):
                _exact_deadlines(conn, [])
            conn.execute("UPDATE standalone_task_limits SET deadline=? WHERE task_key=?", (deadline, key))
    finally:
        conn.rollback()


def test_current_revision_requires_panel_reconciliation_before_upgrade(cluster, tmp_path):
    """The owner must not be repinned to a build that would reject its historical votes."""
    from era.storage.owner_upgrade import check_or_upgrade

    cluster.execute(
        "INSERT INTO artifacts(id,kind,class_key,env,title,body,author_id,status,created_at,source_task_id) "
        "VALUES('version','skill','topic.app','env','title','test','author','верифицированный',5,'task')"
    )
    votes = []
    for judge in ("strict", "context", "practical"):
        votes.append(dict(judge=judge, verdict="принять", reason="ok", model="model"))
        cluster.execute("INSERT INTO judgments VALUES(?, 'version',?, 'принять','ok',3,'model')", (judge, judge))
    data = json.dumps({"голоса_за": 3, "статус": "верифицированный", "вердикты": votes})
    cluster.execute("INSERT INTO events(at,kind,ref,detail) VALUES(4,'панель.вердикт','version',?)", (data,))
    with patch("era.storage.owner_upgrade.schema_name", return_value=cluster.schema):
        assert check_or_upgrade(tmp_path, "scope", [], exact=True)["results"] == 0
        cluster.execute("UPDATE judgments SET reason='different' WHERE judge='strict'")
        for apply in (False, True):
            with pytest.raises(ValueError, match="legacy_panel_reconciliation_required.*votes"):
                check_or_upgrade(tmp_path, "scope", [], exact=True, apply=apply)
        assert cluster.execute("SELECT reason FROM judgments WHERE judge='strict'").required_row()[0] == "different"
        cluster.execute("UPDATE judgments SET reason='ok' WHERE judge='strict'")
        assert check_or_upgrade(tmp_path, "scope", [], exact=True, apply=True)["results"] == 0
