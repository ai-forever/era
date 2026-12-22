"""Strict paraphrase confirmation can permit one joint reading or deny it, never infer an answer."""

import json
from copy import deepcopy

import pytest

from era.core import read_paraphrase
from era.core.decision_policy import decision_mode
from era.core.situation_schema import SituationEncodingError
from era.experience import memory_situation
from era.models.codex_schema import check_local
from tests.test_semantic_address_arbitration import pair


def test_owner_mode_controls_both_reviewers_and_restores_soft(monkeypatch):
    req = dict(proposal_sha256="b" * 64, payload=dict(policy=read_paraphrase.POLICY))
    seen = []

    def model(role, tier, system, user, **kwargs):
        schema = kwargs["response_format"]["json_schema"]["schema"]
        choices = schema["properties"]["verdict"]["enum"]
        seen.append((role, list(choices)))
        assert json.loads(user) == req
        assert ("uncertain" in system) == ("uncertain" in choices)
        vote = dict(proposal_sha256=req["proposal_sha256"], verdict=choices[-1])
        check_local(vote, schema)
        return vote

    monkeypatch.setattr(memory_situation.llm, "ask_role_json", model)
    with decision_mode("soft"):
        assert memory_situation._confirm_alignment("fa", req)["verdict"] == "uncertain"
        with decision_mode("strict"):
            for role in ("fa", "verifier"):
                assert memory_situation._confirm_alignment(role, req)["verdict"] == "different"
        assert memory_situation._confirm_alignment("verifier", req)["verdict"] == "uncertain"
    binary = ["equivalent", "different"]
    soft = binary + ["uncertain"]
    assert seen == [("fa", soft), ("fa", binary), ("verifier", binary), ("verifier", soft)]


@pytest.mark.parametrize("verdict", ["equivalent", "different", "uncertain"])
def test_joint_interpretation_requires_explicit_equivalence(monkeypatch, verdict):
    text = "Where was Mira born?"
    _, first, second = pair(text)
    calls = []

    def model(role, tier, system, user, **kwargs):
        calls.append(role)
        if len(calls) <= 2:
            return deepcopy(first if role == "fa" else second)
        request = json.loads(user)
        assert request["payload"]["policy"] == read_paraphrase.SEMANTIC_POLICY
        schema = kwargs["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["verdict"]["enum"] == ["equivalent", "different"]
        assert "uncertain" not in system and "Insufficient evidence of equivalence means different" in system
        assert "joint interpretation" in system and "Do not guess" in system
        return dict(proposal_sha256=request["proposal_sha256"], verdict=verdict)

    monkeypatch.setattr(memory_situation.llm, "ask_role_json", model)
    with decision_mode("strict"):
        if verdict == "equivalent":
            state = memory_situation.resolve_situation(text, task_scope="user-one")
            assert read_paraphrase.is_semantic(state) and not state["allow_fallback"]
        else:
            with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
                memory_situation.resolve_situation(text, task_scope="user-one")
    assert calls == ["fa", "verifier", "fa"]
