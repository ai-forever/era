"""Exercise receipt recovery and snapshot isolation against a disposable PostgreSQL cluster."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import pytest

from era.storage import pg
from era.hosts.network_owner import NetworkOwner, RequestError
from era.hosts.standalone_session import StandaloneSession, initialize
from era.models import model_transport
from era.foundation.runtime_io import digest

pytestmark = pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="Run only with an isolated disposable database")


class Local:
    seed = ("test", "enrol", [], [], "")
    plan = None
    counts = 0
    facts = 0

    def complete(self, request, *, deadline, is_active):
        assert is_active() and time.time() < deadline
        self.counts += 1
        system, user = [v["content"] for v in request["messages"][:2]]
        if system.startswith("ERA_EXPERIENCE_"):
            from era.experience.experience_intake import FIELDS

            data = json.loads(user.split("\n\nERA_WORKER_CONTEXT_V1")[0])
            if system.startswith("ERA_EXPERIENCE_REQUEST_V1"):
                result = {"guidance": {field: "What did you observe about " + field + " for " + data["task"] + "?" for field in FIELDS}}
            else:
                result = {
                    "items": [
                        {
                            "item": index,
                            **{
                                field: {"reason": issues.get(field, "ok"), "question": ("How did you verify " + field + "?" if field in issues else "")}
                                for field in FIELDS
                            },
                        }
                        for index, issues in enumerate(data["required_issues"])
                    ]
                }
        elif "[СБОРКА]" in system:
            result = dict(name="Local", system_prompt="Perform the requested action.", model_tier="сильная", notes="Offline")
        elif "[ФУНКЦИОНАЛЬНАЯ СИТУАЦИЯ]" in system:
            p = self.plan or {}
            labels = p.get("labels", [])
            fr = json.loads(user)["fragments"]
            result = dict(
                schema="beacon-situation-encoding-v4",
                action_fragment_id=fr[0]["fragment_id"],
                goal=p.get("goal", "enrol"),
                relation="dispatch",
                constraints=labels,
                coverage=[],
                constraint_evidence=[dict(constraint=x, fragment_id=next(z["fragment_id"] for z in fr if x in z["text"])) for x in labels],
                unresolved_discriminators=[],
                subquestions=[],
                requested_sources=[],
            )
            props = request["response_format"]["json_schema"]["schema"]["properties"]
            if "question" in props:
                result["question"] = ""
            if "basis" in props:
                result["basis"] = "Read the assigned task and the explicit constraints."
            if "disposition" in props:
                result["disposition"] = "read"
        elif "Establish only task parameters" in system:
            self.facts += 1
            q = json.loads(user)
            facts = []
            if self.plan and "proposal" in self.plan:
                p = self.plan
                facts = [
                    dict(fact=p["fact"], value=v, fragment_id=q["fragments"][n]["fragment_id"] if n >= 0 else "f" + "0" * 24)
                    for v, n in p.get("pairs", [(p["proposal"], p.get("at", 0))])
                ]
            result = dict(schema="era-task-facts-v1", facts=facts)
        elif "[JUDGE]" in system:
            result = dict(verdict="принять", reason="Fixture", relations=[])
        elif "[OUTCOME VERIFICATION]" in system:
            result = dict(verified=False, reason="No external evidence", artifact_assessments=[])
        elif "preconditions" in system and "subnet" in system:
            tag, goal, pre, labels, body = self.seed
            result = dict(
                kind="skill",
                title=tag + " dispatch",
                preconditions="",
                pre=[],
                subnet="dispatch",
                topic=goal,
                beacon=dict(
                    schema="beacon-v1",
                    address=dict(goal=goal, relation="dispatch", constraints=labels),
                    pre=pre,
                    post=[dict(id="sent", fact="delivered", op="eq", value=True)],
                    dependencies=[],
                    coverage=[],
                ),
            )
        else:
            raise RuntimeError("unhandled fixture role")
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(result, ensure_ascii=False)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )


@pytest.fixture
def profile(tmp_path, monkeypatch):
    from era.foundation import config
    from era.storage import database

    database.close()
    config.configure_process(os.environ)
    for field in config._process_settings:
        monkeypatch.setattr(config, field, getattr(config, field))
    monkeypatch.setattr(config, "_process_settings", None)
    models = dict(model_backend="openrouter", role_models={k: {"model": "local-" + k} for k in ("fa", "worker")}, context_tokens=262144, max_output_tokens=4096)
    transport = Local()
    monkeypatch.setattr(model_transport, "create_transport", lambda *a, **kw: transport)
    cfg = initialize(tmp_path / "owner", "team", models, collect_experience=False)["config"]
    acl = tmp_path / "grants.json"
    acl.write_text(json.dumps({"clients": {"client": {"namespace": "team", "client": "worker", "agent": "writer", "permissions": ["read", "publish"]}}}))
    opened = []

    def create():
        if opened:
            opened[-1].dispose()
        owner = StandaloneSession(cfg)
        opened.append(owner)
        return NetworkOwner(owner, acl)

    try:
        yield create, acl, transport
    finally:
        if opened:
            opened[-1].dispose()
        database.close()


def _task(owner, name="test"):
    scope = {"namespace": "team", "session": "s", "task": name}
    owner.dispatch("client", dict(scope, action="open", text="Prepare an audit", deadline=time.time() + 540.375, class_hint="dispatch"))
    owner.dispatch("client", dict(scope, action="query"))
    return scope


def _report(scope, outcome="success", n=0):
    return dict(
        scope,
        action="report",
        outcome=outcome,
        operation=scope["task"],
        journal="checked",
        result="ok",
        experience_candidates=[f"Record parcel {i} by its identifier and verify its current address before dispatch." for i in range(n)],
    )


def _request(op="test"):
    return {"namespace": "team", "action": "receipt", "operation": op}


@pytest.mark.parametrize("outcome,n", [("unknown", 0), ("success", 0), ("success", 5)])
def test_receipt_revalidation(profile, outcome, n):
    create, acl, transport = profile
    owner = create()
    req = _report(_task(owner), outcome, n)
    first = owner.dispatch("client", req)
    assert first["state"] in {"completed", "held"}
    count = transport.counts
    owner = create()
    assert owner.cached_receipt("client", _request()) == first
    assert owner.dispatch("client", req) == first
    assert transport.counts == count
    owner._committed.clear()
    owner.db.execute("UPDATE network_publications SET request_hash='other'")
    with pytest.raises(RequestError, match="report_recovery_conflict"):
        owner.cached_receipt("client", _request())
    acl.write_text('{"clients":{}}')
    with pytest.raises(RequestError, match="access_denied"):
        owner.cached_receipt("client", _request())


def _certificates(folder: Path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import ipaddress
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    issuer = ec.generate_private_key(ec.SECP256R1())
    ca = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test authority")])
    ids = {}
    for name in ("ca", "server", "writer", "reader", "other"):
        private = issuer if name == "ca" else ec.generate_private_key(ec.SECP256R1())
        subject = ca if name == "ca" else x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca)
            .serial_number(x509.random_serial_number())
            .public_key(private.public_key())
            .not_valid_before(now - timedelta(minutes=2))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=name == "ca", path_length=None), critical=True)
        )
        if name == "server":
            cert = cert.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        signed = cert.sign(issuer, hashes.SHA256())
        (folder / f"{name}.pem").write_bytes(signed.public_bytes(serialization.Encoding.PEM))
        if name != "ca":
            (folder / f"{name}.key").write_bytes(
                private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            )
        ids[name] = hashlib.sha256(signed.public_bytes(serialization.Encoding.DER)).hexdigest()
    return ids


@contextmanager
def _https(owner, folder):
    from era.hosts import network

    with network._Server(("127.0.0.1", 0), network._Handler) as server:
        server.memory = owner
        server.context = network._tls(folder / "ca.pem", folder / "server.pem", folder / "server.key", server=True)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()

        def send(client, body):
            return network.request(
                f"https://127.0.0.1:{server.server_port}", folder / "ca.pem", folder / f"{client}.pem", folder / f"{client}.key", body, timeout=10
            )

        try:
            yield send, server
        finally:
            server.shutdown()
            worker.join(8)


def test_cold_receipt_at_capacity(profile, tmp_path):
    """The first mTLS replay succeeds even with every ordinary connection occupied."""
    create, acl, transport = profile
    ids = _certificates(tmp_path)
    grants = {ids[x]: dict(namespace="team", client=x, agent=x, permissions=["read", "publish"]) for x in ("writer", "reader", "other")}
    acl.write_text(json.dumps({"clients": grants}))
    owner = create()
    for principal in ("writer", "reader"):
        scope = dict(namespace="team", session="s", task="test")
        owner.dispatch(ids[principal], dict(scope, action="open", text="Prepare an audit", deadline=time.time() + 540.375, class_hint="dispatch"))
        query = dict(scope, action="query")
        owner.dispatch(ids[principal], query)
        if principal == "writer":
            original = owner.dispatch(ids[principal], _report(scope, "success", 1))
    owner = create()
    calls = transport.counts
    with _https(owner, tmp_path) as (send, server), ThreadPoolExecutor(max_workers=2) as pool:
        ordinary = pg.get_pool()
        # A client can receive its response just before the server thread
        # releases its connection. Size all three barriers from the idle owner.
        baseline = ordinary.get_stats()
        capacity = baseline["pool_max"] - baseline["pool_size"] + baseline["pool_available"]
        for mode in ("cold", "warm", "evicted"):
            if mode == "evicted":
                for i in range(1025):
                    owner._remember(f"padding{i}", {"state": "completed"})
            assert (digest([["team", "writer", "writer"], "test"]) in owner._committed) == (mode == "warm")
            held = []
            try:
                for _ in range(capacity):
                    held.append(ordinary.getconn(timeout=3))
                occupied = ordinary.get_stats()
                assert occupied["pool_size"] == occupied["pool_max"] and occupied["pool_available"] == 0
                blocked = pool.submit(send, "reader", query)
                until = time.monotonic() + 3
                while ordinary.get_stats()["requests_waiting"] < 1 and time.monotonic() < until:
                    time.sleep(0.01)
                assert ordinary.get_stats()["requests_waiting"] == 1 and server.dispatch_lock.locked()
                time.sleep(0.45)
                start = time.monotonic()
                assert pool.submit(send, "writer", _request()).result(timeout=1.95) == original
                assert not blocked.done() and server.dispatch_lock.locked()
                print("isolated-receipt", mode, round((time.monotonic() - start) * 1000, 1))
            finally:
                for conn in held:
                    ordinary.putconn(conn)
            assert blocked.result(timeout=6)["borrow_id"]
        with pytest.raises(RequestError) as exc:
            send("other", _request())
        assert exc.value.status == 404
        del grants[ids["writer"]]
        acl.write_text(json.dumps({"clients": grants}))
        with pytest.raises(RequestError) as exc:
            send("writer", _request())
        assert exc.value.status == 403
        assert send("reader", query)["borrow_id"]
        assert transport.counts == calls


def test_reserved_report_requires_owner_and_exact_recovery(profile, monkeypatch):
    create, _, transport = profile
    owner = create()
    before = owner.db.execute("SELECT COUNT(*) FROM events WHERE kind='FA_publication'").required_row()[0]
    for i in range(12):
        n = (0, 1, 3, 5)[i % 4]
        name = f"r{i}"
        req = _report(_task(owner, name), "success", n)
        payload = {k: req[k] for k in ("outcome", "journal", "result", "experience_candidates")}
        op = digest([["team", "worker", "writer"], name])

        def stop(*args, **kwargs):
            raise RuntimeError("interrupted_before_dispatch")

        with monkeypatch.context() as test:
            test.setattr(owner.owner, "submit_report", stop)
            with pytest.raises(RuntimeError, match="interrupted_before_dispatch"):
                owner.dispatch("client", req)
        assert owner.cached_receipt("client", _request(name)) is None
        assert owner.dispatch("client", req)["state"] == "unresolved"
        token = owner.owner.host_key_path
        with pytest.raises(PermissionError):
            owner.resume_reserved(op, payload, owner_key_file=owner.grants_path)
        with pytest.raises(ValueError, match="reserved_report_mismatch"):
            owner.resume_reserved(op, {**payload, "journal": "different"}, owner_key_file=token)

        def resume(owner=owner, op=op, payload=payload, token=token):
            from era.storage import database

            try:
                return owner.resume_reserved(op, payload, owner_key_file=token)
            finally:
                database.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(resume) for _ in range(2)]
            first, repeat = [f.result(timeout=25) for f in futures]
        assert first == repeat and first["state"] == "completed"
        assert len(first["candidates"]) == n
        count = transport.counts
        if n == 5:
            owner = create()
        assert owner.cached_receipt("client", _request(name)) == first
        assert owner.dispatch("client", req) == first
        assert transport.counts == count
    assert owner.db.execute("SELECT COUNT(*) FROM events WHERE kind='FA_publication'").required_row()[0] == before + 12


def test_snapshot_interruption_before_publish(profile, tmp_path, monkeypatch):
    import subprocess
    from era.storage import database as db, full_snapshot as fs, pg_schema
    from era.foundation import config

    create, _, _ = profile
    owner = create()
    owner.owner.dispose()
    src = db.connect()
    source = pg_schema.schema_name(config.DB_PATH)
    src.execute("INSERT INTO events(at,kind,ref,detail) SELECT 1,'noise','',repeat(md5(i::text),4) FROM generate_series(1,60000) i")
    for frozen in (False, True):
        src.execute(
            "INSERT INTO meta(key,value) VALUES ('snapshot_frozen',?),('snapshot_effective_time','165.5') ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("1" if frozen else "0",),
        )
        baseline = dict(src.execute("SELECT key,value FROM meta"))
        target = tmp_path / f"snapshot-{frozen}"

        def terminate_dump(cmd, **kwargs):
            assert cmd[0] == "pg_dump"
            archive = Path(cmd[cmd.index("--file") + 1])
            with subprocess.Popen(cmd, env=kwargs["env"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
                until = time.monotonic() + 8
                while time.monotonic() < until and proc.poll() is None:
                    if archive.exists() and archive.stat().st_size > 10000:
                        proc.terminate()
                        proc.wait(timeout=5)
                        assert proc.returncode
                        raise InterruptedError("interrupted_dump")
                raise AssertionError("dump was not interrupted")

        with monkeypatch.context() as test:
            test.setattr(fs.subprocess, "run", terminate_dump)
            with pytest.raises(InterruptedError, match="interrupted_dump"):
                fs.create(target, frozen=not frozen)
        assert not target.exists()
        independent = pg.PgConnection(pg.checkout(), schema=source)
        try:
            assert dict(independent.execute("SELECT key,value FROM meta")) == baseline
        finally:
            independent.close()
        db.close()
        if frozen:
            with pytest.raises(ValueError, match="frozen"):
                create()
        else:
            reopened = create()
            _task(reopened, "after-interruption")
            reopened.owner.dispose()
        src = db.connect()
        assert dict(src.execute("SELECT key,value FROM meta WHERE key LIKE 'snapshot_%'")) == {k: v for k, v in baseline.items() if k.startswith("snapshot_")}
        fs.create(target, frozen=not frozen)


def test_same_and_renamed_restore_to_empty_databases(profile, tmp_path, monkeypatch):
    import uuid
    from era.storage import database as db, full_snapshot as fs, pg_schema
    from era.storage.schema_readiness import REQUIRED_TABLES
    from era.foundation import config

    create, _, _ = profile
    owner = create()
    owner.dispatch("client", _report(_task(owner), "success", 1))
    owner.owner.dispose()
    src = db.connect()
    snapshot = tmp_path / "snap"
    manifest = fs.create(snapshot, frozen=False, effective_time=789)
    original = Path(config.DB_PATH)

    def contents(c):
        return {
            table: sorted(row[0] for row in c.execute(f'SELECT row_to_json(t)::text FROM "{table}" t')) for table in sorted(REQUIRED_TABLES) if table != "meta"
        }

    def baseline(c):
        return (
            fs._logical(c),
            dict(c.execute("SELECT key,value FROM meta")),
            list(map(tuple, c.execute("SELECT sequencename,last_value FROM pg_sequences WHERE schemaname=current_schema() ORDER BY 1"))),
        )

    tables = contents(src)
    state = baseline(src)
    with pytest.raises(FileExistsError):
        fs.restore(snapshot, original)
    for index, target in enumerate((original, tmp_path / "renamed" / "era.db")):
        dest = pg_schema.schema_name(target)
        name = "restore_" + uuid.uuid4().hex[:12]
        src.execute(f'CREATE DATABASE "{name}"')
        with monkeypatch.context() as test:
            test.setenv("ERA_PG_DBNAME", name)
            manifest_path = snapshot / "manifest.json"
            pristine = manifest_path.read_bytes()
            manifest_path.write_text(json.dumps({**manifest, "logical_sha256": "a" * 64}))
            with pytest.raises(ValueError, match="restored_memory_hash_mismatch"):
                fs.restore(snapshot, target)
            raw = pg.checkout()
            try:
                assert (
                    not raw.closed
                    and not raw.execute("SELECT 1 FROM pg_namespace WHERE nspname IN (%s,%s) OR nspname LIKE 'era_restore_%%'", (dest, src.schema)).fetchone()
                )
            finally:
                pg.release(raw)
            manifest_path.write_bytes(pristine)
            assert baseline(src) == state
            fs.restore(snapshot, target)
            conn = pg.PgConnection(pg.checkout(), schema=dest, settings=pg.settings_from_env())
            try:
                assert contents(conn) == tables
                assert baseline(conn)[0] == state[0]
                assert baseline(conn)[2] == state[2]
                expected_meta = {**state[1], "snapshot_frozen": "0", "snapshot_effective_time": "789.0"}
                assert dict(conn.execute("SELECT key,value FROM meta")) == expected_meta
            finally:
                conn.close()
    assert baseline(src) == state
    for i in range(2):
        src.execute("INSERT INTO events(at,kind,ref) VALUES(1,'post_restore',?)", (str(i),))
    assert src.execute("SELECT COUNT(*) FROM events WHERE kind='post_restore'").required_row()[0] == 2


@pytest.mark.skipif(os.environ.get("ERA_RUN_RECEIPT_LOAD") != "yes", reason="Opt in to the local mTLS concurrency exercise")
def test_mixed_receipt_load(profile, tmp_path):
    create, acl, _ = profile
    ids = _certificates(tmp_path)
    grants = {ids[x]: dict(namespace="team", client=x, agent=x, permissions=["read", "publish"]) for x in ("writer", "reader", "other")}
    acl.write_text(json.dumps({"clients": grants}))
    owner = create()
    queries = {}
    for principal in ("writer", "reader", "other"):
        scope = dict(namespace="team", session="s", task="test")
        owner.dispatch(ids[principal], dict(scope, action="open", text="Prepare an audit", deadline=time.time() + 540.375, class_hint="dispatch"))
        query = dict(scope, action="query")
        response = owner.dispatch(ids[principal], query)
        if principal == "writer":
            original = owner.dispatch(ids[principal], _report(scope, "success", 1))
        else:
            queries[principal] = (query, response)
    sizes = (1, 2, 4, 6, 7, 8, 12, 15) * 4
    stats = pg.get_pool().get_stats()
    initial = stats["pool_size"] - stats["pool_available"]

    def check_free():
        for _ in range(150):
            stats = pg.get_pool().get_stats()
            if stats["pool_size"] - stats["pool_available"] == initial and not stats["requests_waiting"]:
                return
            time.sleep(0.01)
        raise AssertionError("pool not drained")

    for restart in range(2):
        if restart:
            owner = create()
        with _https(owner, tmp_path) as (send, _server), ThreadPoolExecutor(max_workers=16) as workers:
            for i in range(28):
                principal = "reader" if i % 2 else "other"
                assert send(principal, queries[principal][0]) == queries[principal][1]
            check_free()
            if restart:
                for size in sizes:
                    group = []
                    for i in range(size):
                        principal = "reader" if i % 2 else "other"
                        group.append((workers.submit(send, principal, queries[principal][0]), queries[principal][1]))
                    time.sleep(0.45)
                    assert send("writer", _request()) == original
                    for future, expected in group:
                        assert future.result(timeout=10) == expected
                    check_free()
            print("receipt-load", stats["pool_max"], restart, 28, sum(sizes) if restart else 0, flush=True)


def test_lost_publication_ack_is_reconciled_without_rejudging(profile, monkeypatch):
    create, _, transport = profile
    owner = create()
    req = _report(_task(owner), "success", 5)

    def interrupted(*a, **kw):
        raise RuntimeError("interrupted_journal_commit")

    with monkeypatch.context() as test:
        test.setattr(owner.owner.service.journal, "commit_publication", interrupted)
        with pytest.raises(RuntimeError, match="interrupted_journal_commit"):
            owner.dispatch("client", req)
    calls = transport.counts
    owner = create()
    assert owner.cached_receipt("client", _request()) is None
    with monkeypatch.context() as test:
        test.setattr(owner.owner.service.journal, "commit_publication", interrupted)
        with pytest.raises(RuntimeError, match="interrupted_journal_commit"):
            owner.dispatch("client", _request())
    assert owner.cached_receipt("client", _request()) is None
    expected = owner.dispatch("client", _request())
    assert expected["state"] == "completed" and len(expected["candidates"]) == 5
    owner = create()
    assert owner.cached_receipt("client", _request()) == expected
    assert owner.dispatch("client", req) == expected
    assert owner.db.execute("SELECT COUNT(*) FROM events WHERE kind='FA_publication'").required_row()[0] == 1
    assert owner.db.execute("SELECT COUNT(*) FROM events WHERE kind='task_result'").required_row()[0] == 1
    assert transport.counts == calls


def test_interrupted_tasks_and_generation(profile, monkeypatch):
    from era.experience import fa, fa_agents, polygon, settings
    from era.storage import database
    from era.models import llm

    create, _, _ = profile
    owner = create()
    c = database.connect()
    for i, kind in enumerate(("unknown", "interrupted", "failure", "failure", "failure")):
        req = _report(_task(owner, f"n{i}"), kind)
        response = owner.dispatch("client", req)
        assert response["state"] == ("held" if i < 2 else "completed")
    aid, env, cls = tuple(c.execute("SELECT id,env,class_key FROM agents WHERE status='активен' AND class_key='dispatch'").required_row())
    assert fa_agents._agent_health(aid)["sample_n"] == 3
    with pytest.raises((ValueError, RuntimeError, RequestError)):
        _task(owner, "depleted")
    assert c.execute("SELECT needs_rebuild FROM agents WHERE id=?", (aid,)).required_row()[0]
    assert polygon.add_task("Report the code ALPHA", must_contain=["ALPHA"], env=env, class_key=cls, holdout=1)

    def answer(role, *args, **kwargs):
        if role == "fa":
            return {"name": "tested", "system_prompt": "Return the requested code.", "model_tier": "сильная"}
        assert role == "worker"
        return dict(done=True, result="ALPHA", outcome="успех", applied=[], new_experience="")

    with monkeypatch.context() as test:
        test.setattr(llm, "ask_role_json", answer)
        generation = fa.next_generation(aid, operation_id="replacement")
    assert generation["passed"], generation.get("reason", generation.get("note", generation.get("mode")))
    scope = _task(owner, "new-generation")
    new = c.execute("SELECT id FROM agents WHERE status='активен' AND parent_id=?", (aid,)).required_row()[0]
    assert owner.dispatch("client", _report(scope, "success"))["state"] == "completed"
    # Isolate the routing rule from the separate verification engine.
    c.execute("UPDATE borrows SET verified=1 WHERE agent_id=? AND outcome='успех'", (new,))
    for minimum in range(1, 5):
        settings.set_("ROUTING_MIN_OBSERVATIONS", minimum)
        health = fa_agents._agent_health(new)
        assert health["sample_n"] == 1 and health["verified_success_n"] == 1
        assert health["observing"] == (minimum > 1)
