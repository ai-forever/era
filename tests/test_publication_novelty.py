"""Exercise direct and reviewed worker publication against the actual PostgreSQL journal."""

from __future__ import annotations

import json
import time

import pytest

from era.experience import novelty
from era.storage import database as db
from era.storage.panel_integrity import panel_discrepancies
from tests import test_network_receipt_recovery as lab

profile = lab.profile


def _open(owner, name):
    scope = dict(namespace="team", session="external-" + name, task=name)
    owner.dispatch("client", dict(scope, action="open", text="Prepare an audit", deadline=time.time() + 540, class_hint="dispatch"))
    delivery = owner.dispatch("client", dict(scope, action="query"))
    return scope, delivery


def _capture(transport, monkeypatch):
    prior = transport.complete
    calls = []

    def record(request, **kw):
        if "[JUDGE]" in request["messages"][0]["content"]:
            calls.append(request["messages"][1]["content"])
        return prior(request, **kw)

    monkeypatch.setattr(transport, "complete", record)
    return calls


@lab.pytestmark
def test_direct_then_related_from_empty_read_and_reopen(profile, monkeypatch):
    create, _, transport = profile
    owner = create()
    calls = _capture(transport, monkeypatch)
    # Both original reads are empty. B must consider A's newly admitted card.
    a, first = _open(owner, "a")
    b, second = _open(owner, "b")
    assert not first["artifacts"] and not second["artifacts"]
    raw = lab._report(a, n=1)
    direct = owner.dispatch("client", raw)
    (admitted,) = direct["candidates"]
    aid = admitted["id"]
    assert admitted["decision"] == "accepted" and admitted["novelty"] == "new"
    assert not admitted["panel_called"] and "votes_accept" not in admitted and not calls
    assert not db.judge_records().recorded_votes(aid) and not db.judge_records().has_verdict(aid)
    assert not panel_discrepancies(db.connect().execute)
    owner = create()
    assert owner.dispatch("client", raw) == direct and not calls
    changed = lab._report(b, n=1)
    changed["experience_candidates"] = ["Check an extra seal before dispatching a parcel."]
    related = owner.dispatch("client", changed)
    (candidate,) = related["candidates"]
    assert candidate["novelty"] == "related" and candidate["panel_called"] and candidate["votes_accept"] == 3
    assert len(calls) == 3 and all(aid in prompt for prompt in calls)
    assert len(db.judge_records().recorded_votes(candidate["id"])) == 3
    assert not panel_discrepancies(db.connect().execute)
    owner = create()
    assert owner.dispatch("client", changed) == related and len(calls) == 3
    c, third = _open(owner, "c")
    assert {row["id"] for row in third["artifacts"]} == {aid, candidate["id"]}
    repeated = owner.dispatch("client", lab._report(c, n=1))
    (row,) = repeated["candidates"]
    assert row["decision"] == "skipped" and row["artifact_id"] == aid and not repeated["admitted"] and len(calls) == 6
    assert row["novelty"] == "related" and row["panel_called"] and row["votes_accept"] == 3
    assert not db.judge_records().recorded_votes(aid)
    assert db.connect().execute("SELECT COUNT(*) FROM artifacts").required_row()[0] == 2
    assert create().dispatch("client", lab._request("c")) == repeated and len(calls) == 6


@lab.pytestmark
def test_unrelated_same_class_after_successful_retrieval(profile, monkeypatch):
    create, _, transport = profile
    owner = create()
    calls = _capture(transport, monkeypatch)
    a, _ = _open(owner, "a")
    direct = owner.dispatch("client", lab._report(a, n=1))
    b, delivery = _open(owner, "b")
    assert delivery["artifacts"][0]["id"] == direct["admitted"][0]["id"]
    transport.seed = ("frequency", "measure oscillation", [], [], "")
    raw = lab._report(b, n=1)
    raw["experience_candidates"] = ["Derive oscillator frequency from three consecutive wave crests."]
    other = owner.dispatch("client", raw)
    assert other["candidates"][0]["novelty"] == "new" and not calls
    assert create().dispatch("client", raw) == other


@lab.pytestmark
def test_concurrent_insert_between_plan_and_commit(profile, monkeypatch):
    """A second PG connection commits after preparation but before the final writer lock."""
    from era.storage.judge_records import JudgeRecords
    from era.storage import pg

    create, _, transport = profile
    owner = create()
    calls = _capture(transport, monkeypatch)
    a, _ = _open(owner, "race")
    original = JudgeRecords.lock_publication
    inserted = []

    def interleave(self):
        if not inserted:
            separate = pg.PgConnection(pg.checkout(), schema=db.connect().schema)
            try:
                current = separate.execute("SELECT id FROM artifacts WHERE status='новый'").required_row()[0]
                separate.execute(
                    "INSERT INTO artifacts(id,kind,class_key,env,title,body,preconditions,version,author_id,status,created_at,beacon_json) "
                    "SELECT 'art_parallel',kind,class_key,env,title,'Prior parcel process',preconditions,1,author_id,'верифицированный',created_at,beacon_json "
                    "FROM artifacts WHERE id=?",
                    (current,),
                )
                separate.commit()
                inserted.append(current)
            finally:
                separate.close()
        original(self)

    monkeypatch.setattr(JudgeRecords, "lock_publication", interleave)
    result = owner.dispatch("client", lab._report(a, n=1))
    assert result["candidates"][0]["novelty"] == "related" and len(calls) == 3
    assert all("art_parallel" in p for p in calls)
    assert not panel_discrepancies(db.connect().execute)


@lab.pytestmark
def test_persistent_corpus_change_stops_after_three_atomic_attempts(profile, monkeypatch):
    """Even a conflict after crediting the author must roll back the whole publication."""
    from era.experience import judges, operations, weights
    from era.foundation import config
    from era.hosts.autonomy_backend import PublicationInterrupted

    create, _, _ = profile
    owner = create()
    scope, _ = _open(owner, "unstable")
    apply_group = judges.apply_publication_group
    attempts = []

    def conflict_after_credit(aids):
        if len(attempts) >= 3:
            pytest.fail("A fourth publication attempt would restart the unstable corpus loop")
        (credit,) = apply_group(aids)
        assert credit["delta"] > 0 and weights.rep_get(credit["author_id"], credit["topic"]) > 0
        attempts.append(credit)
        raise novelty.CorpusChanged

    monkeypatch.setattr(judges, "apply_publication_group", conflict_after_credit)
    with pytest.raises(PublicationInterrupted) as interrupted:
        owner.dispatch("client", lab._report(scope, n=1))
    assert len(attempts) == 3 and attempts[0] == attempts[1] == attempts[2]
    assert not interrupted.value.automatic_retry
    oid = interrupted.value.operation_id
    receipt = operations.inspect(oid)
    assert receipt["state"] == "failed" and receipt["error"]["error_type"] == novelty.CorpusChanged.__name__
    assert not operations.data(oid).get("publication_settled")

    # A resumable typed draft survives. No published version, admission event or reward does.
    credit = attempts[0]
    (aid,) = credit["artifact_ids"]
    (draft,) = db.connect().execute("SELECT id,status FROM artifacts").fetchall()
    assert draft["id"] == aid and draft["status"] == config.ST_NEW
    assert weights.rep_get(credit["author_id"], credit["topic"]) == 0
    assert not db.connect().execute("SELECT 1 FROM events WHERE kind IN ('опыт.новый','панель.репутация_отчёта')").fetchone()
    assert not owner.db.execute("SELECT 1 FROM network_publications WHERE receipt IS NOT NULL").fetchone()


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"supersedes": "art_known"}, "predecessor"),
        ({"body": "Read art_known, version 1."}, "reference"),
        ({"body": "Confirm the limit is 20 kilograms."}, "content_overlap"),
    ],
)
def test_non_address_signals(change, expected):
    other = dict(id="art_known", body="Confirm the limit is 10 kilograms.", class_key="shipping", version=1)
    assert novelty.link(dict({"body": "Nothing in common.", "class_key": "orders"}, **change), other) == expected


def test_offsets_are_not_a_novel_contribution():
    raw = "Type: check\naction: Look at the seal."
    assert novelty._body(raw + "\nEvidence journal[31:36] SHA256: " + "1" * 64) == raw
    assert novelty._body(raw + "\nEvidence journal[0:5] SHA256: " + "2" * 64) == raw


@lab.pytestmark
def test_full_source_new_then_related_preserves_tail_and_no_duplicate(profile, monkeypatch):
    create, _, transport = profile
    owner = create()
    complete = transport.complete
    paid = []

    def offline(request, **kw):
        sys, user = [m["content"] for m in request["messages"][:2]]
        if "[JUDGE]" in sys:
            paid.append(sys)
        if "[ADDRESSED DOCUMENT ENCODER]" in sys:
            source = json.loads(user.split("\n\nERA_WORKER_CONTEXT_V1")[0])
            i = source["part_index"]
            answer = dict(
                kind="skill",
                title="Inspect parcel",
                preconditions="",
                pre=[],
                summary="Read labels",
                unrepresentable_requirements=[],
                beacon=dict(
                    schema="beacon-v1",
                    address=dict(goal="enrol", relation="dispatch", constraints=[]),
                    pre=[],
                    post=[dict(id="read", fact="identifier", op="eq", value=True)],
                    dependencies=[],
                    coverage=[],
                ),
                required_parts=[] if i == 0 else [0],
                obligations=[dict(id="line", text="check parcel", quote=source["text"][:8])],
            )
        elif "[ADDRESSED DOCUMENT GLOBAL]" in sys:
            source = json.loads(user.split("\n\nERA_WORKER_CONTEXT_V1")[0])
            answer = dict(
                verdict="принять",
                reason="fixture",
                source_sha256=source["source_sha256"],
                covered_parts=[0, 1],
                global_required_parts=[],
                blocked_parts=[],
                global_obligations=[],
            )
        else:
            return complete(request, **kw)
        return dict(
            choices=[dict(message=dict(role="assistant", content=json.dumps(answer, ensure_ascii=False)), finish_reason="stop")],
            usage=dict(prompt_tokens=30, completion_tokens=25),
            _era_transport=dict(backend="openrouter", model=request["model"], status="completed", physical_attempts=None, client_requests=1, cost_usd=None),
        )

    monkeypatch.setattr(transport, "complete", offline)
    text = "Inspect parcel label. " * 550 + "Last instruction. Read identifier."
    a, _ = _open(owner, "long-a")
    req = dict(lab._report(a), experience_candidates=[text])
    direct = owner.dispatch("client", req)
    assert len(direct["admitted"]) == 2 and all(r["novelty"] == "new" for r in direct["candidates"]) and not paid
    assert {db.judge_records().artifact(c["id"])["body"] for c in direct["admitted"]} == {text[:12000], text[12000:]}
    assert not panel_discrepancies(db.connect().execute)
    owner = create()
    assert owner.dispatch("client", req) == direct and not paid
    b, _ = _open(owner, "long-b")
    duplicate = owner.dispatch("client", dict(lab._report(b), experience_candidates=[text]))
    assert not duplicate["admitted"] and duplicate["candidates"][0]["decision"] == "skipped" and len(paid) == 9
    assert duplicate["candidates"][0]["panel_called"] is True
    paid.clear()
    c, _ = _open(owner, "long-c")
    updated = dict(lab._report(c), experience_candidates=[text.replace("parcel", "packet")])
    related = owner.dispatch("client", updated)
    assert len(related["admitted"]) == 2 and all(r["novelty"] == "related" for r in related["candidates"])
    assert len(paid) == 15
    assert not panel_discrepancies(db.connect().execute)
    assert create().dispatch("client", updated) == related and len(paid) == 15
