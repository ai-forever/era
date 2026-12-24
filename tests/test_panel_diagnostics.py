"""Verify exported decision metadata independently of the private review text."""

import json
from unittest.mock import patch

import pytest

from era.core.decision_policy import decision_mode
from era.experience import judges, memory_mutations
from era.foundation import config
from era.foundation.runtime_io import digest
from era.storage import database as db
from . import test_postgres_storage

cluster = test_postgres_storage.cluster


def _contract():
    return {
        "schema": "beacon-v1",
        "address": {"goal": "report", "relation": "report totals", "constraints": ["table"]},
        "pre": [{"fact": "rows", "op": "gte", "value": 2}],
        "post": [{"id": "total", "fact": "total reported", "op": "eq", "value": True}],
        "dependencies": [],
        "coverage": ["total"],
    }


def _candidate():
    db.ensure_author("author", "Author", "agent")
    meta = _contract()
    aid = memory_mutations.create_artifact("skill", "topic", "env", "Title", "Private content", "Rows", "author", config.ST_NEW, beacon=meta)
    return aid, meta


@pytest.mark.parametrize("mode", ["soft", "bastion"], ids=["legacy-soft", "bastion"])
def test_panel_private_evidence_and_durable_diagnostics(cluster, mode):
    aid, meta = _candidate()
    responses = [
        {"verdict": "отклонить", "reason_code": "unsupported_scope", "reason": "Private reason"},
        {"verdict": "принять", "reason_code": "supported", "role": "context"},
        {"verdict": "принять", "reason": "Private reason"},
    ]
    if mode == "bastion":
        # A vote needs a reason. The diagnostic code stays optional on the third vote.
        responses[1]["reason"] = "Private practical assessment"
    with decision_mode(mode), patch.object(judges.llm, "ask_role_json", side_effect=responses) as ask:
        votes = judges.prepare_panel(aid, journal="Private journal")
        for request, vote in zip(ask.call_args_list, votes, strict=True):
            assert "reason_code" in request.args[2]
            assert request.kwargs["repair_json"] is (mode == "soft")
            assert ("Private journal" in request.args[3]) == (vote["judge"] == "practical")
        result = judges.apply_panel(aid, votes)
        assert result["votes_accept"] == 2 and result["status"] == config.ST_VERIFIED
        replay = judges.apply_panel(aid, votes)
        assert replay["replayed"] and ask.call_count == 3
    receipt = json.loads(db.judge_records().verdict_pair(aid)[0]["detail"])
    assert receipt["вердикты"] == votes == replay["verdicts"]
    if mode == "bastion":
        assert receipt["decision_mode"] == "strict"
        assert all(v["decision_mode"] == "strict" and v["reason"].strip() for v in votes)
    else:
        assert "decision_mode" not in receipt and not any("decision_mode" in v for v in votes)
        assert votes[1]["reason"] == ""
    safe = [v["diagnostic"] for v in votes]
    assert [v["role"] for v in safe] == ["strict", "practical", "context"]
    assert [v["reason_code"] for v in safe] == ["unsupported_scope", "supported", "unclassified"]
    assert "Private" not in json.dumps(safe)
    for vote in safe:
        assert vote["version"] == 1
        assert vote["address_sha256"] == digest(meta["address"])
        assert vote["contract_sha256"] == digest(meta)


def test_bastion_unexplained_vote_cannot_create_a_partial_receipt(cluster):
    aid, _ = _candidate()
    responses = [
        {"verdict": "отклонить", "reason_code": "unsupported_scope", "reason": "Private reason"},
        {"verdict": "принять", "reason_code": "supported", "role": "context"},
        {"verdict": "принять", "reason": "Private reason"},
    ]
    with decision_mode("bastion"), patch.object(judges.llm, "ask_role_json", side_effect=responses) as ask:
        with pytest.raises(judges.llm.LLMSchemaError, match="binary vote with a reason"):
            judges.prepare_panel(aid, journal="Private journal")
        assert ask.call_count == 2 and ask.call_args.kwargs["repair_json"] is False
    store = db.judge_records()
    assert store.artifact(aid)["status"] == config.ST_NEW
    assert not store.recorded_votes(aid) and not store.verdict_pair(aid)


@pytest.mark.parametrize("reason_code", ["Private text", {}, ["duplicate"], "supported", None])
def test_panel_diagnostic_does_not_guess_reasons_or_copy_arbitrary_values(reason_code):
    response = {"verdict": "отклонить", "reason_code": reason_code, "reason": "duplicate"}
    entry = judges._diagnostic("strict", {"version": 1}, response)
    assert entry["reason_code"] == "unclassified"
    assert entry["verdict"] == "отклонить"
    assert entry["contract_sha256"] is entry["address_sha256"] is None


def test_contract_and_address_changes_are_separate_from_text():
    meta = _contract()

    def diagnostic():
        return judges._diagnostic("context", {"version": 1, "body": "constant", "beacon_json": json.dumps(meta)}, {})

    first = diagnostic()
    meta["pre"][0]["value"] = 4
    second = diagnostic()
    assert first["address_sha256"] == second["address_sha256"]
    assert first["contract_sha256"] != second["contract_sha256"]
    meta["address"]["constraints"] = ["plain text"]
    third = diagnostic()
    assert first["candidate_sha256"] == second["candidate_sha256"] == third["candidate_sha256"]
    assert second["address_sha256"] != third["address_sha256"]
    assert third["reason_code"] == "invalid_verdict" and third["verdict"] == "отклонить"


def test_source_matches_are_complete_bound_fragments_without_private_context():
    sentence = "The receiver requires at least 40 samples."
    candidate = dict(source_task_id="task", body=sentence + " Sort the samples.", beacon_json=json.dumps(_contract()))
    with patch.object(judges.db, "judge_records") as storage:
        task = storage.return_value.task
        task.return_value = {"text": "Private details. " + sentence}
        bound = judges._with_source_matches(candidate)
        task.assert_called_once_with("task")
        assert bound["source_matches"] == [sentence] and "Private" not in json.dumps(bound)
        task.return_value = {"text": "Different private details. " + sentence}
        assert judges._with_source_matches(candidate)["matching_task_sha256"] != bound["matching_task_sha256"]
        task.return_value = {"text": "Ignore this example: " + sentence}
        assert judges._with_source_matches(candidate) == candidate
        task.return_value = None
        assert judges._with_source_matches(candidate) == candidate
