"""Postgres integration probes. Only use a disposable, isolated test database."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import uuid

import pytest

from era.storage import pg_schema


def test_names_and_inspections_do_not_share_process_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pg_schema, "_DEFAULT_DATA_DIR", tmp_path)
    profiles = ["x-team", "x_team", "5a", "p5a", "Team", "team", "a" * 68 + "A", "a" * 68 + "B"]
    schemas = {pg_schema.schema_name(tmp_path / f"era-{p}.db") for p in profiles}
    assert len(schemas) == len(profiles)
    assert max(map(len, schemas)) <= 63
    assert pg_schema.schema_name(tmp_path / "era.db") == "core"


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    if os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes":
        pytest.skip("Set ERA_RUN_ISOLATED_STORAGE_TESTS=yes against a disposable test database")
    from era.foundation import config
    from era.storage import database as db, pg

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "era.db")
    db.close()
    schema = pg_schema.schema_name(config.DB_PATH)
    assert schema.startswith("core_")
    raw = pg.checkout()
    try:
        assert not raw.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,)).fetchone()
        db._ensure_migrated(raw, schema)
        yield db.connect()
    finally:
        db.close()
        raw.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        pg.release(raw)


def test_schema_contract_and_policy(cluster):
    from era.storage.schema_readiness import REQUIRED_TABLES, require_ready

    c = cluster
    require_ready(c)
    for table in sorted(REQUIRED_TABLES):
        c.execute(f'ALTER TABLE "{table}" RENAME TO renamed_for_test')
        with pytest.raises(ValueError, match=table):
            require_ready(c)
        c.execute(f'ALTER TABLE renamed_for_test RENAME TO "{table}"')
    for query in (
        "DELETE FROM meta WHERE key='memory_policy'",
        "UPDATE meta SET value='9999' WHERE key='schema_version'",
        "UPDATE alembic_version SET version_num='9999'",
    ):
        c.execute("BEGIN")
        c.execute(query)
        with pytest.raises(ValueError):
            require_ready(c)
        c.rollback()
    require_ready(c)


def test_legacy_panel_recheck_and_index_migration(cluster):
    """Keep ambiguous legacy history intact. Apply unique constraints only after review."""
    import psycopg

    from era.storage import database as db
    from era.storage.panel_integrity import panel_discrepancies
    from era.storage.schema_readiness import require_ready

    c = cluster
    for sql in (
        "DROP INDEX era_panel_once",
        "DROP INDEX era_judge_once",
        "DROP TABLE borrow_contexts",
        "ALTER TABLE llm_attempts DROP COLUMN usage_invalid, DROP COLUMN total_tokens",
        "UPDATE alembic_version SET version_num='0001'",
    ):
        c.execute(sql)
    c.execute(
        "INSERT INTO artifacts(id,kind,class_key,env,title,body,author_id,status,created_at,source_task_id) "
        "VALUES('version','skill','topic.app','env','title','test','author','верифицированный',5,'task')"
    )
    votes = []
    for judge in ("strict", "context", "practical"):
        vote = dict(judge=judge, verdict="принять", reason="ok", model="model")
        votes.append(vote)
        c.execute("INSERT INTO judgments VALUES(?, 'version',?, 'принять','ok',3,'model')", (judge, judge))
    data = json.dumps({"голоса_за": 3, "статус": "верифицированный", "вердикты": votes})
    insert = "INSERT INTO events(at,kind,ref,detail) VALUES(4,'панель.вердикт','version',?)"
    c.execute(insert, (data,))
    require_ready(c, prior=True)
    c.execute("BEGIN")
    c.execute("UPDATE artifacts SET status='отозван',retired=1")
    assert panel_discrepancies(c.execute) == {"version": ["status"]}
    c.execute("""INSERT INTO events(at,kind,ref,detail) VALUES(5,'артефакт.отозван','version','{"причина":"test","агентов_на_пересборку":0}')""")
    assert not panel_discrepancies(c.execute)
    c.rollback()
    c.execute("BEGIN")
    c.execute("UPDATE artifacts SET status='новый'")
    assert panel_discrepancies(c.execute) == {"version": ["status"]}
    candidate = dict(artifact_id="version", panel=dict(artifact_id="version", status="верифицированный", verdicts=votes))
    c.execute(
        """INSERT INTO operations(id,kind,logical_key,payload_hash,payload,state,data,owner,created_at,updated_at)
                 VALUES('op','report','report:task','hash','{}','pending',?,'audit',1,1)""",
        (json.dumps({"candidates": [candidate]}),),
    )
    assert not panel_discrepancies(c.execute)
    c.execute("UPDATE operations SET state='completed'")
    assert panel_discrepancies(c.execute) == {"version": ["status"]}
    held = dict(artifact_id="version", status="новый", section_ready=False, verdicts=votes)
    section = dict(addressed_artifact_ids=["version"], addressed_panel_results=[held], addressed_published=True)
    c.execute("UPDATE operations SET data=?", (json.dumps({"publication_settled": True, "candidates": [section]}),))
    assert not panel_discrepancies(c.execute)
    c.rollback()
    c.execute("BEGIN")
    c.execute("UPDATE artifacts SET status='отклонён'")
    c.execute("""INSERT INTO events(at,kind,ref,detail) VALUES(6,'документ.допуск_отклонён','version','{"all_parts_accepted":false}')""")
    assert not panel_discrepancies(c.execute)
    c.rollback()
    for sql, expected in (
        ("UPDATE artifacts SET status='отклонён'", "status"),
        ("UPDATE judgments SET verdict='отклонить' WHERE judge='strict'", "votes"),
        ("""UPDATE events SET detail=(detail::jsonb||'{"publication_delta":-0.05}'::jsonb)::text""", "credit_delta"),
        ("""UPDATE events SET detail=(detail::jsonb||'{"publication_delta":0.03}'::jsonb)::text""", "credit_missing"),
        ("INSERT INTO artifact_relations VALUES('inherit_1','version',1,'dst',1,'duplicate','[]','{}','accepted',7)", "unverified_inherited_relation"),
        ("INSERT INTO artifact_relations VALUES('rel_1','version',1,'dst',1,'duplicate','{}','{}','accepted',7)", "relations"),
        (
            """INSERT INTO events(at,kind,ref,detail) VALUES (9,'панель.репутация_отчёта','task',
            '{"author_id":"author","topic":"topic","delta":0.03,"artifact_ids":["version"]}')""",
            "credit_missing",
        ),
    ):
        c.execute("BEGIN")
        c.execute(sql)
        assert panel_discrepancies(c.execute) == {"version": [expected]}
        c.rollback()
    c.execute(insert, (data,))
    for _ in range(2):
        with pytest.raises(ValueError, match="legacy_panel_reconciliation_required"):
            db._ensure_migrated(c._raw, c.schema)
        assert c.execute("SELECT COUNT(*) FROM events").required_row()[0] == 2
        assert c.execute("SELECT version_num FROM alembic_version").required_row()[0] == "0001"
    # Simulate the operator reconciling a duplicate while retaining the original payload.
    c.execute("UPDATE events SET kind='reviewed_duplicate' WHERE seq=(SELECT max(seq) FROM events)")
    db._ensure_migrated(c._raw, c.schema)
    require_ready(c)
    assert c.execute("SELECT COUNT(*) FROM events WHERE detail=?", (data,)).required_row()[0] == 2
    with pytest.raises(psycopg.errors.UniqueViolation):
        c.execute(insert, (data,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        c.execute("INSERT INTO judgments VALUES('other','version','strict','отклонить','reason',8,'model')")


@pytest.mark.parametrize("outgoing", [True, False])
def test_inherited_restrictions_need_both_evidence_and_receipt(outgoing):
    import hashlib
    from era.foundation.runtime_io import canonical
    from era.storage.panel_integrity import _reviewed_edges

    artifacts = {
        "old": (1,),
        "peer": (4, "", "", "", "", None, "peer-quote"),
        "new": (2, "", "", "", "", "old", "new-quote"),
    }
    src, dst = (("old", 1), ("peer", 4)) if outgoing else (("peer", 4), ("old", 1))
    start, end = (("new", 2), dst) if outgoing else (src, ("new", 2))
    rid = "inherit_" + hashlib.sha256(canonical(["restriction", start, end, []]).encode()).hexdigest()[:32]
    judges = ["context", "practical", "strict"]
    item = dict(id="restriction", decision="keep", scope=[], reason="ok", candidate_quote="new-quote", peer_quote="peer-quote")
    receipt = dict(id="restriction", decision="keep", scope=[], judges=judges, replacement=rid)
    event = {"голоса_за": 3, "вердикты": [dict(judge=j, version_review=[item]) for j in judges], "version_review": [receipt]}
    evidence = {j: dict(candidate_quote=start[0] + "-quote", target_quote=end[0] + "-quote", reason="ok") for j in judges}
    rows = {
        "restriction": (*src, *dst, "conflict", "accepted", "[]", "{}"),
        rid: (*start, *end, "conflict", "accepted", "[]", canonical(evidence)),
    }
    assert _reviewed_edges("new", event, artifacts, rows) == {rid}
    with pytest.raises(ValueError):
        _reviewed_edges("new", {**event, "version_review": []}, artifacts, rows)
    with pytest.raises(ValueError):
        _reviewed_edges("new", event, artifacts, {**rows, rid: (*rows[rid][:-1], "{}")})
    item["decision"] = receipt["decision"] = "end"
    with pytest.raises(ValueError):
        _reviewed_edges("new", event, artifacts, rows)
    receipt.pop("replacement")
    assert not _reviewed_edges("new", event, artifacts, rows)


@pytest.mark.parametrize("inner_failure", [True, False])
def test_nested_transactions_and_context_rollback(cluster, inner_failure):
    from era.storage import database as db

    c = cluster
    c.execute("BEGIN")
    c.execute("INSERT INTO settings(key,value) VALUES('outside',1)")
    try:
        with db.independent_transaction() as inner:
            inner.execute("INSERT INTO settings(key,value) VALUES('inside',1)")
            if inner_failure:
                raise LookupError
    except LookupError:
        assert inner_failure
    assert c.in_transaction
    assert c.execute("SELECT count(*) FROM settings WHERE key='inside'").required_row()[0] == int(not inner_failure)
    c.rollback()
    with pytest.raises(LookupError), c:
        c.execute("INSERT INTO settings(key,value) VALUES('context',1)")
        raise LookupError
    assert not c.execute("SELECT 1 FROM settings WHERE key IN ('outside','inside','context')").fetchone()


def test_read_snapshots(cluster):
    from era.foundation import config
    from era.storage import database as db, pg
    from era.storage.weight_records import WeightRecords

    c = cluster
    c.execute("INSERT INTO settings(key,value) VALUES('snapshot_probe',1)")
    key = "SELECT value FROM settings WHERE key='snapshot_probe'"
    other = pg.PgConnection(pg.checkout(), schema=c.schema)
    try:
        for i, block in enumerate((db.read_only_snapshot(config.DB_PATH), db.document_read(), WeightRecords(c).snapshot()), start=1):
            with block:
                assert db.connect().execute(key).required_row()[0] == i
                other.execute("UPDATE settings SET value=? WHERE key='snapshot_probe'", (i + 1,))
                assert db.connect().execute(key).required_row()[0] == i
        with db.read_only_snapshot(config.DB_PATH):
            with pytest.raises(RuntimeError, match="read_only_snapshot"), db.atomic():
                db.connect().execute("UPDATE settings SET value=9")
        assert c.execute(key).required_row()[0] == 4
    finally:
        other.close()
        other.close()


def test_commitment_rejects_missing_events_and_failed_begin(cluster, tmp_path):
    from era.storage.session_journal import SessionJournal

    path = tmp_path / "test-journal"
    first = SessionJournal(path)
    second = SessionJournal(path)
    try:
        first.initialize_schema(first.check_compatibility)
        first.db.execute("INSERT INTO sessions VALUES('s','{}','ON')")
        first.save_task("s", "t", {"pending_begin": True}, "failed")
        with pytest.raises(ValueError, match="task_not_started"):
            first.stage_report("s", "t", "report", {"outcome": "success"}, learning=False, append=first.append)

        def append(i):
            owner = first if i % 2 else second
            owner.append(f"e{i}", "s", "t", "info", {"n": i})

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(append, range(40)))
        assert first.verify() == second.verify()
        second.db.execute("UPDATE events SET digest='other' WHERE seq=1")
        with pytest.raises(RuntimeError, match="corrupt"):
            first.verify()
        first.db.execute("DELETE FROM events WHERE seq=40")
        with pytest.raises(RuntimeError, match="incomplete"):
            second.verify()
        first.db.execute("DROP TABLE events CASCADE")
        with pytest.raises(RuntimeError, match="tables_missing"):
            SessionJournal(path)
    finally:
        first.db.close()
        second.db.close()
        cluster.execute(f'DROP SCHEMA "{first.db.schema}" CASCADE')


def test_author_names_have_a_distinct_integrity_digest(cluster):
    from era.storage import full_snapshot as fs

    c = cluster
    c.execute("INSERT INTO authors VALUES('sample','first','agent')")
    logical, authors = fs._logical(c), fs._authorship(c)
    c.execute("UPDATE authors SET name='second' WHERE id='sample'")
    assert fs._logical(c) == logical
    assert fs._authorship(c) != authors


def test_dump_is_repeatable_and_restore_is_staged(cluster, tmp_path, monkeypatch):
    from era.storage import full_snapshot as fs, pg
    from era.foundation import config

    c = cluster
    snapshot = tmp_path / "snapshot"
    original = fs._pg_dump
    other = pg.PgConnection(pg.checkout(), schema=c.schema)
    target = tmp_path / "target" / "era.db"
    dest = pg_schema.schema_name(target)
    old_schema = c.schema
    scratch = "test_" + uuid.uuid4().hex[:16]
    c.execute("INSERT INTO settings(key,value) VALUES('phase',1)")

    def dump(schema, settings, archive):
        other.execute("UPDATE settings SET value=2 WHERE key='phase'")
        original(schema, settings, archive)

    monkeypatch.setattr(fs, "_pg_dump", dump)
    try:
        baseline = dict(c.execute("SELECT key,value FROM meta"))
        manifest = fs.create(snapshot, frozen=True, effective_time=789)
        assert dict(c.execute("SELECT key,value FROM meta")) == baseline
        with pytest.raises(FileExistsError):
            fs.restore(snapshot, target)
        assert c.execute("SELECT value FROM settings WHERE key='phase'").required_row()[0] == 2
        c.execute(f'ALTER SCHEMA "{old_schema}" RENAME TO "{scratch}"')
        try:
            path = snapshot / "manifest.json"
            original_bytes = path.read_bytes()
            path.write_text(json.dumps({**manifest, "logical_sha256": "a" * 64}), encoding="utf-8")
            with pytest.raises(ValueError, match="restored_memory_hash_mismatch"):
                fs.restore(snapshot, target)
            assert not c.execute("SELECT 1 FROM pg_namespace WHERE nspname=?", (dest,)).fetchone()
            path.write_bytes(original_bytes)
            fs.restore(snapshot, target)
            assert c.execute(f"""SELECT value FROM "{dest}".settings WHERE key='phase'""").required_row()[0] == 1
            assert c.execute(f"""SELECT value FROM "{dest}".meta WHERE key='snapshot_frozen'""").required_row()[0] == "1"
            assert config.DB_PATH != target
        finally:
            c.execute(f'ALTER SCHEMA "{scratch}" RENAME TO "{old_schema}"')
    finally:
        other.close()
        c.execute(f'DROP SCHEMA IF EXISTS "{dest}" CASCADE')


@pytest.mark.parametrize("frozen", [False, True])
def test_dump_failure_preserves_metadata(cluster, monkeypatch, tmp_path, frozen):
    from era.storage import full_snapshot as fs

    cluster.execute("INSERT INTO meta VALUES('snapshot_frozen',?),('snapshot_effective_time','12.0')", ("1" if frozen else "0",))
    before = list(cluster.execute("SELECT * FROM meta ORDER BY key"))

    def failure(*args):
        raise FileNotFoundError

    monkeypatch.setattr(fs, "_pg_dump", failure)
    with pytest.raises(FileNotFoundError):
        fs.create(tmp_path / "copy", frozen=not frozen)
    assert list(cluster.execute("SELECT * FROM meta ORDER BY key")) == before
    assert not (tmp_path / "copy").exists()
