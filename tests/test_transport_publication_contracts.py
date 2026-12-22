"""Independent regression cases for transport, publication and version constraints."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading
from unittest.mock import patch

import pytest

from era.experience import judges, memory_mutations, version_review, weights
from era.foundation import config
from era.foundation.callcontext import token_charge
from era.models.transport_common import complete_text, parse_usage, unique_object
from era.storage import database as db
from . import test_postgres_storage

cluster = test_postgres_storage.cluster


@pytest.mark.parametrize("level", ["response", "choice", "message", "native"])
def test_error_dominates_completed_envelope(level):
    msg = {"role": "assistant", "content": "ok"}
    choice = {"message": msg, "finish_reason": "stop"}
    response = {"choices": [choice]}
    assert complete_text(response) == "ok"
    if level == "native":
        choice["native_finish_reason"] = "length"
    else:
        dict(message=msg, choice=choice, response=response)[level]["error"] = {"message": "failure"}
    assert complete_text(response) is None


def test_duplicate_fields_and_mixed_usage():
    with pytest.raises(ValueError):
        json.loads('{"m":{"k":1,"k":2}}', object_pairs_hook=unique_object)
    assert parse_usage({"total_tokens": 12}) == {"total_tokens": 12}
    assert parse_usage({"total_tokens": 7, "completion_tokens": 9})["usage_invalid"]
    assert token_charge(100, None, None, 12) == (12, 12, False)
    assert token_charge(100, 5, 7, 9) == (100, 12, True)
    assert token_charge(100, 115, None) == (115, 115, True)
    assert token_charge(100, True, 0) == (100, 0, True)


@pytest.mark.parametrize("depth", [1, 2, 6])
def test_dependency_cannot_be_removed_unless_satisfied(depth):
    done = {"op": "eq", "fact": "stage", "value": "done"}

    def row(i):
        dep = {"version": 1, "artifact_id": str(i + 1)}
        if i == 0:
            dep["satisfied_by"] = done
        return {"version": 1, "retired": 0, "beacon_json": json.dumps({"dependencies": [dep]})}

    with patch.object(db, "beacon_relations_records") as storage:
        storage.return_value.artifact.side_effect = lambda key: row(int(key))
        with pytest.raises(ValueError, match="requires_displaced_dependency"):
            version_review.check_replacement(row(0), str(depth), [])
        version_review.check_replacement(row(0), str(depth), [done])


@pytest.mark.parametrize("outgoing", [True, False])
def test_explicit_version_vote_and_unresolved_restriction(outgoing):
    row = dict(id="rel", peer="peer", version=1, outgoing=outgoing, relation="conflict", scope=[], body="other", contract="{}")
    cand = dict(id="v2", version=2, body="new", version_edges=[row])

    def vote(i, decision):
        return dict(judge=str(i), version_review=[dict(id="rel", decision=decision, reason="checked", candidate_quote="new", peer_quote="other", scope=[])])

    with patch.object(db, "beacon_relations_records") as storage:
        with pytest.raises(ValueError, match="incomplete"):
            version_review.apply(cand, [{"judge": "a"}])
        with pytest.raises(ValueError, match="needs_review"):
            version_review.apply(cand, [vote(0, "keep"), vote(1, "revise"), vote(2, "end")])
        assert version_review.apply(cand, [vote(0, "end"), vote(1, "keep"), vote(2, "end")])[0]["decision"] == "end"
        store = storage.return_value
        store.record_first_verdict.assert_not_called()
        store.recorded_verdict.side_effect = lambda *args: {"state": "accepted", "evidence_json": store.record_first_verdict.call_args.args[7]}
        receipt = version_review.apply(cand, [vote(0, "keep"), vote(1, "keep"), vote(2, "end")])
        assert receipt[0]["replacement"].startswith("inherit_")
        args = store.record_first_verdict.call_args.args
        assert (args[1], args[3]) == (("v2", "peer") if outgoing else ("peer", "v2"))


def create_pending(c):
    db.ensure_author("author", "Author", "agent")
    c.execute(
        "INSERT INTO artifacts(id,kind,class_key,env,title,body,author_id,status,created_at) VALUES('cand','skill','topic.app','env','title','test','author',?,5)",
        (config.ST_NEW,),
    )
    with patch.object(judges.llm, "ask_role_json", return_value=dict(verdict="принять", reason="ok")):
        return judges.prepare_panel("cand", fail_closed=True)


@pytest.mark.parametrize("conflict", [True, False])
def test_two_panels_exactly_once(cluster, conflict):
    votes = create_pending(cluster)
    barrier = threading.Barrier(2)

    def submit(changed):
        try:
            proposed = [dict(v, reason="different") if changed else v for v in votes]
            barrier.wait(timeout=10)
            try:
                return "replayed" if judges.apply_panel("cand", proposed).get("replayed") else "applied"
            except ValueError as exc:
                assert "replay_conflict" in str(exc)
                return "conflict"
        finally:
            db.close()

    with ThreadPoolExecutor(2) as pool:
        assert set(pool.map(submit, [False, conflict])) == {"applied", "conflict" if conflict else "replayed"}
    assert len(db.judge_records().verdict_pair("cand")) == 1
    assert len(db.judge_records().recorded_votes("cand")) == 3
    assert weights.rep_get("author", "topic") == pytest.approx(0.03, abs=1e-5)
    assert memory_mutations.revoke("cand", "test")["revoked"]
    assert memory_mutations.revoke("cand", "again")["already_revoked"]
    assert cluster.execute("SELECT COUNT(*) FROM events WHERE kind='артефакт.отозван'").fetchone()[0] == 1


def test_changed_candidate_never_uses_stale_votes(cluster):
    votes = create_pending(cluster)
    cluster.execute("UPDATE artifacts SET retired=1 WHERE id='cand'")
    with pytest.raises(ValueError, match="ineligible"):
        judges.apply_panel("cand", votes)
    cluster.execute("UPDATE artifacts SET retired=0 WHERE id='cand'")
    with pytest.raises(ValueError, match="stale"):
        judges.apply_panel("cand", votes)
    assert not db.judge_records().verdict_pair("cand")
    assert not db.judge_records().recorded_votes("cand")
