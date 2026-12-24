"""Mixed-policy beacon writes through a real owner, with a deterministic local FA."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from era.core.decision_policy import memory_mode
from era.foundation.autonomy_journal import canonical, digest
from era.hosts import shared_graph
from era.hosts.network_owner import NetworkOwner, RequestError
from era.hosts.standalone_session import StandaloneSession, initialize
from era.models.model_registry import ModelProvider, use_model_provider
from era.models.model_role_transport import active_role

POLICIES = {"a": "anarchy", "s": "solo"}
STATUS = {"anarchy": "fa_unreviewed", "solo": "fa_selected"}
BASE = {"type": "procedure", "goal": "Pack exhibit frames", "action": "Use corner pads on every frame."}
EXTRA = {**BASE, "action": "Label each packed frame with its shelf code."}
CATEGORY = "exhibits.packing"


@pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Disposable PostgreSQL required")
@pytest.mark.parametrize("route", ["asa", "sas", "legacy", "a", "s"])
def test_shared_revisions(tmp_path, route):
    # A standalone process binds to one core root for its entire life.
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, sys.path)))
    proc = subprocess.run(
        [sys.executable, "-B", __file__, route, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == 0, proc.stderr[-2500:]


class Local:
    def __init__(self):
        self.calls = []
        self.packets = []

    def complete(self, request, *, deadline, is_active):
        assert is_active() and active_role.get() == "fa"
        field = request["response_format"]["json_schema"]
        data = json.loads(request["messages"][1]["content"])
        self.packets.append(data)
        assert data["mode"] == memory_mode()
        cards = data["cards"]
        self.calls.append((memory_mode(), field["name"], [v["id"] for v in cards]))
        if field["name"] == "era_fa_write_v1":
            options = field["schema"]["properties"]["decision"]["enum"]
            assert ("reject" in options) == (memory_mode() == "solo")
            if not cards:
                reply = dict(decision="new", target="")
            else:
                (head,) = cards
                duplicated = canonical(data["incoming"]) in head["body"].splitlines()
                kind = "copy" if duplicated else "addition"
                # A valid JSON field with an inconsistent target makes the second
                # write fail after the first revision has been inserted in PostgreSQL.
                target = "" if data["incoming"].get("action") == "Malformed proposal" else head["id"]
                reply = dict(decision=kind, target=target)
        else:
            assert field["name"] == "era_fa_search_v1"
            reply = {"ids": [v["id"] for v in cards]}
        return dict(
            model=request["model"],
            _era_transport=dict(status="completed", backend="offline", model=request["model"], model_identity_verified=True),
            choices=[dict(message=dict(role="assistant", content=json.dumps(reply)), finish_reason="stop")],
        )


def _dispatch(net, key, action, **data):
    return net.dispatch("fp", dict(namespace="team", session="gallery", task=key, action=action, **data))


def _open(net, key, category=CATEGORY):
    return _dispatch(net, key, "open", text="Pack the new frames", class_hint=category, deadline=time.time() + 240)


def _report(opened, key, items):
    return dict(
        operation=key,
        outcome="success",
        result="Frames packed",
        journal="Packing log for " + key,
        positive_experience={"context_id": opened["experience_request"]["context_id"], "items": items},
    )


def _get(net, key, category=CATEGORY):
    _open(net, key, category)
    try:
        answer = _dispatch(net, key, "query")
        assert answer["memory_mode"] == net.owner.memory_mode
        assert not answer["ready_to_execute"] and not answer["artifacts"]
        assert all(not card["executable"] for card in answer["advisories"])
        return answer["advisories"]
    finally:
        _dispatch(net, key, "close")


def _receipt(net, key):
    request = dict(namespace="team", action="receipt", operation=key)
    cached = net.cached_receipt("fp", request)
    assert cached == net.dispatch("fp", request)
    return cached


def _snapshot(owner):
    # Take the physical graph and the publication journal from the same
    # connection. A hidden orphan would escape a test using only query().
    core = shared_graph._schema(owner)
    tables = ("beacon_origins", "fa_tasks", "fa_publications", core + ".artifacts", core + ".links")
    with owner.service.journal.transaction():
        return {t: sorted(canonical(dict(r)) for r in owner.service.db.execute(f"SELECT * FROM {t}")) for t in tables}


def _history(owner):
    return sorted(shared_graph.rows(owner, CATEGORY, include_history=True), key=lambda v: v["version"])


def _stable(row):
    # Supersession and revocation may change liveness, never historical content.
    return {k: v for k, v in row.items() if k not in ("retired", "status")}


def _atomic_failure(net, opened, key, local):
    before = _snapshot(net.owner)
    count = len(local.calls)
    broken = _report(opened, key, [EXTRA, dict(EXTRA, action="Malformed proposal")])
    with pytest.raises(ValueError, match="inconsistent_fa_target"):
        _dispatch(net, key, "report", **broken)
    assert len(local.calls) == count + 2
    assert local.calls[-2][-1] != local.calls[-1][-1]  # second classification saw the provisional head
    assert _snapshot(net.owner) == before
    assert net.cached_receipt("fp", dict(namespace="team", action="receipt", operation=key)) is None
    assert net.owner.service.verify_journal()["status"] == "verified"


def _mixed(cfg, acl, modes, local):
    saved = []
    receipts = []
    with StandaloneSession(cfg) as owner:
        net = NetworkOwner(owner, acl)
        for i, (mode, item, relation) in enumerate(zip(modes, (BASE, BASE, EXTRA), ("new", "copy", "addition"), strict=True)):
            if mode != owner.memory_mode:
                assert owner.switch_memory_mode(mode)["memory_mode"] == mode
            key = "write-" + str(i)
            opened = _open(net, key)
            if i == 2:
                _atomic_failure(net, opened, key, local)
            request = _report(opened, key, [item])
            receipt = _dispatch(net, key, "report", **request)
            count = len(local.calls)
            assert receipt == _dispatch(net, key, "report", **request) == _receipt(net, key)
            assert len(local.calls) == count
            with pytest.raises(RequestError, match="operation_payload_changed"):
                _dispatch(net, key, "report", **dict(request, result="changed"))
            assert receipt["application_verification"] == {"state": "not_verified", "credited": False}
            assert receipt["fa_decisions"][0]["reason"] == relation
            receipts.append(receipt)
            (created,) = receipt["admitted"]
            (row,) = list(shared_graph.rows(owner, CATEGORY))
            assert row["id"] == created["id"] and row["version"] == i + 1 == created["version"]
            assert row["status"] == STATUS[mode] and row["origin_mode"] == mode
            assert row["family"] == (saved[0]["id"] if saved else row["id"])
            assert row["parent"] == (saved[-1]["id"] if saved else None)
            assert row["author"] == opened["agent_id"] and row["relation"] == relation
            assert row["body"] == canonical(BASE) + ("\n" + canonical(EXTRA) if i == 2 else "")
            assert row["origins"] == sorted(set(modes[: i + 1]))
            assert row["contains_unreviewed"] == ("anarchy" in modes[: i + 1])
            expected = [{name: v[name] for name in ("id", "author", "origin_mode", "version", "relation", "source_hash")} for v in reversed(saved)]
            assert row["lineage"] == expected
            assert not row["retired"]
            saved.append(_stable(row))
            history = _history(owner)
            assert [_stable(v) for v in history] == saved
            assert [v["retired"] for v in history] == [True] * i + [False]
            assert [v["status"] for v in history] == [STATUS[m] for m in modes[: i + 1]]
            (visible,) = _get(net, "reader-" + str(i))
            assert {name: visible[name] for name in row} == row
            assert visible["review"] == mode and visible["content_sha256"] == digest(row["body"])
            assert _get(net, "unrelated-" + str(i), "other") == []
            assert owner.service.verify_journal()["status"] == "verified"

        assert len({r["id"] for r in saved}) == len({r["author"] for r in saved}) == 3
        core = shared_graph._schema(owner)
        links = owner.service.db.execute(f"SELECT src,dst FROM {core}.links WHERE rel='supersedes'")
        assert {(r[0], r[1]) for r in links} == {(saved[j]["id"], saved[j - 1]["id"]) for j in (1, 2)}
        # The privileged Bastion reader sees the full evidence chain, while
        # pending review metadata must not contain the procedure body.
        owner.switch_memory_mode("bastion")
        (pending,) = shared_graph.pending(owner, CATEGORY, "Pack the new frames")
        assert pending["id"] == saved[-1]["id"] and pending["contains_unreviewed"]
        assert BASE["action"] not in str(pending) and EXTRA["action"] not in str(pending)
        review = shared_graph.review_source(owner, saved[-1]["id"], 3)
        sources = review["prior_sources"] + [review["source"]]
        assert [s["item"] for s in sources] == [BASE, BASE, EXTRA]
        assert [digest(s) for s in sources] == [r["source_hash"] for r in saved]
        assert review["requires"] == "ordinary_bastion_report"
        owner.release_between_desktop_commands()

    with StandaloneSession(cfg) as owner:
        net = NetworkOwner(owner, acl)
        assert owner.memory_mode == "bastion"
        assert [_stable(v) for v in _history(owner)] == saved
        for i, mode in enumerate(modes):
            owner.switch_memory_mode(mode)
            assert _receipt(net, "write-" + str(i)) == receipts[i]
            (read,) = _get(net, "reopen-" + str(i))
            assert read["lineage"] == saved[-1]["lineage"] and read["contains_unreviewed"]
        # Revoke the retired root while the opposite policy is selected.
        owner.switch_memory_mode(modes[1])
        root = saved[0]["id"]
        assert net.dispatch("fp", dict(namespace="team", action="revoke", artifact=root, reason="Source withdrawn")) == {"revoked": root}
        for mode in POLICIES.values():
            owner.switch_memory_mode(mode)
            assert _get(net, "withdrawn-" + mode) == []
        owner.switch_memory_mode("bastion")
        assert not shared_graph.pending(owner, CATEGORY, "Pack the new frames")
        with pytest.raises(ValueError, match="inactive_candidate"):
            shared_graph.review_source(owner, saved[-1]["id"], 3)
        gone = _history(owner)
        assert [_stable(v) for v in gone] == saved
        assert all(v["retired"] and v["status"] == "отозван" for v in gone)
        assert owner.service.verify_journal()["status"] == "verified"


def _legacy(cfg, acl, local):
    prior, withdrawn = "fa-legacy", "fa-withdrawn"
    body = canonical(BASE) + "\n" + canonical(EXTRA)
    with StandaloneSession(cfg) as owner:
        db = owner.service.db
        with owner.service.journal.transaction():
            db.execute("""CREATE TABLE fa_items(lane TEXT,class_name TEXT,artifact TEXT,version INTEGER,
                kind TEXT,content TEXT,author TEXT,updated DOUBLE PRECISION,revoked INTEGER DEFAULT 0,
                PRIMARY KEY(lane,artifact))""")
            for mode, aid, version, text, revoked in [
                ("anarchy", prior, 4, body, 0),
                ("solo", withdrawn, 7, canonical(BASE), 1),
            ]:
                db.execute(
                    "INSERT INTO fa_items VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        digest(["team", mode]),
                        CATEGORY,
                        aid,
                        version,
                        "procedure",
                        text,
                        "former-author",
                        time.time() - 50,
                        revoked,
                    ),
                )
        owner.release_between_desktop_commands()
    with StandaloneSession(cfg) as owner:
        net = NetworkOwner(owner, acl)
        hist = _history(owner)
        assert [(v["id"], v["version"], v["relation"]) for v in hist] == [(prior, 4, "legacy"), (withdrawn, 7, "legacy")]
        assert [v["origin_mode"] for v in hist] == ["anarchy", "solo"]
        assert [v["retired"] for v in hist] == [False, True]
        assert all(not v["lineage"] and not v["parent"] and v["author"] == "former-author" for v in hist)
        owner.switch_memory_mode("solo")
        (visible,) = _get(net, "legacy-read")
        assert visible["id"] == prior and visible["body"] == body and visible["contains_unreviewed"]
        owner.release_between_desktop_commands()
    with StandaloneSession(cfg) as owner:
        net = NetworkOwner(owner, acl)
        assert _history(owner) == hist
        item = dict(BASE, action="Store frames upright.")
        key = "extend-import"
        request = _report(_open(net, key), key, [item])
        _dispatch(net, key, "report", **request)
        (head,) = _get(net, "legacy-extended")
        assert head["version"] == 5 and head["parent"] == head["family"] == prior
        assert head["body"] == body + "\n" + canonical(item)
        assert head["origins"] == ["anarchy", "solo"] and len(head["lineage"]) == 1
        assert head["lineage"][0]["id"] == prior and head["lineage"][0]["version"] == 4
        assert owner.service.verify_journal()["status"] == "verified"
    with StandaloneSession(cfg) as owner:
        assert len(_history(owner)) == 3
        assert [v["id"] for v in shared_graph.rows(owner, CATEGORY)] == [head["id"]]


def _task_binding(cfg, acl, local):
    with StandaloneSession(cfg) as owner:
        net = NetworkOwner(owner, acl)
        old = _open(net, "old")
        _dispatch(net, "old", "close")
        args = dict(text="Pack frames", class_hint=CATEGORY, deadline=time.time() + 180)
        criterion = "Pack only frames designated for export."
        opened = _dispatch(net, "writer", "open", **args, done_criteria=criterion)
        assert _dispatch(net, "writer", "open", **args, done_criteria=criterion) == opened
        with pytest.raises(ValueError, match="identity_or_deadline_changed"):
            _dispatch(net, "writer", "open", **args, done_criteria="Pack all frames.")
        req = _report(opened, "writer", [BASE])
        before = _snapshot(owner)
        for invalid in [_report(old, "writer", [BASE]), dict(req, positive_experience={"items": [BASE]})]:
            with pytest.raises(RequestError, match="experience_context_mismatch") as error:
                _dispatch(net, "writer", "report", **invalid)
            assert error.value.status == 409 and not local.calls and _snapshot(owner) == before
        saved = _dispatch(net, "writer", "report", **req)
        assert local.packets[-1]["done_criteria"] == criterion
        assert _dispatch(net, "writer", "report", **req) == _receipt(net, "writer") == saved
        with pytest.raises(RequestError, match="operation_payload_changed"):
            _dispatch(net, "writer", "report", **_report(old, "writer", [BASE]))
        assert len(local.calls) == 1
        (card,) = saved["admitted"]
        for key, rule in (("in", "Include framed photos."), ("out", "Exclude framed photos.")):
            _dispatch(net, key, "open", **args, done_criteria=rule)
            answer = _dispatch(net, key, "query", query="How to protect the glass?")
            assert local.packets[-1]["done_criteria"] == rule
            assert criterion not in str(answer)
            _dispatch(net, key, "close")
        owner.switch_memory_mode("bastion")
        trace = owner.review_source(card["id"], card["version"])
        assert trace["source"]["done_criteria"] == criterion
        assert trace["source"]["context_id"] == opened["experience_request"]["context_id"]
        assert digest(trace["source"]) == trace["candidate"]["source_hash"]


def _entry(route, tmp):
    acl = tmp / "grants.json"
    acl.write_text(
        json.dumps({"clients": {"fp": dict(client="user", agent="worker", namespace="team", permissions=["read", "publish", "revoke"])}}), encoding="utf8"
    )
    roles = ("worker", "fa", "verifier", "condense", "judge", "reviser")
    settings = dict(model_backend="offline", role_models={k: {"model": "offline-" + k} for k in roles}, context_tokens=262144, max_output_tokens=4096)
    local = Local()
    with use_model_provider(ModelProvider("offline", lambda cfg: local)):
        modes = [POLICIES[ch] for ch in route] if route != "legacy" else ["anarchy"]
        cfg = initialize(tmp / "owner", "team", settings, memory_mode=modes[0])["config"]
        if route == "legacy":
            _legacy(cfg, acl, local)
        elif route in POLICIES:
            _task_binding(cfg, acl, local)
        else:
            _mixed(cfg, acl, modes, local)


if __name__ == "__main__":
    assert os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") == "yes"
    _entry(sys.argv[1], Path(sys.argv[2]))
