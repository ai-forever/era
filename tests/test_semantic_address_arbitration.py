"""Independent initial readings with owner-scoped final FA arbitration for fact search."""

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from era.core import read_paraphrase as rp
from era.core.instruction_review import agree, seal_review, validate_review
from era.core.situation_schema import SituationEncodingError
from era.experience import memory_situation as ms
from era.foundation.runtime_io import digest
from tests.test_dual_label_approval import good, inputs


def pair(text="Where was Mira born?"):
    f, a, b = inputs(text=text)
    a.update(goal="determine natal locality", relation="individual to natal locality")
    b.update(goal="identify birthplace", relation="person to birthplace")
    return f, a, b


@pytest.mark.parametrize("text", ["Where was Mira born?", "To what city does Mira's birthplace correspond?", "Где родилась Мира?"])
def test_scoped_final_review(text):
    _, a, b = pair(text)
    calls = []

    def model(role, tier, system, user, **flags):
        calls.append(role)
        assert not flags["repair_json"]
        if len(calls) <= 2:
            return deepcopy(a if role == "fa" else b)
        assert "[READ PARAPHRASE]" in system and "final FA" in system
        x = json.loads(user)
        p = x["payload"]
        assert p["policy"] == rp.SEMANTIC_POLICY
        assert p["action"]["source_quote"] == text and digest(p) == x["proposal_sha256"]
        assert p["reading_roles"] == ["fa", "verifier"] and p["readings"] == [digest(a), digest(b)]
        assert p["block_reason"] == "independent_readings_disagree" and p["disagreement_fields"] == ["goal", "relation"]
        assert p["options"] == [{k: row[k] for k in ("goal", "relation")} for row in (a, b)]
        return good(role, x)

    with rp.semantic_review(), patch.object(ms.llm, "ask_role_json", side_effect=model):
        result = ms.resolve_situation(text, task_scope="user-one")
    assert calls == ["fa", "verifier", "fa"]
    assert rp.is_semantic(result) and not result["allow_fallback"]
    assert result["goal"] == a["goal"]
    validate_review(result)
    receipt = result["encoding_evidence"]["review"]["alignment"]
    assert set(receipt["confirmations"]) == {"fa"}
    receipt["options"].reverse()
    seal_review(result)
    assert not rp.is_semantic(result)
    with pytest.raises(SituationEncodingError):
        validate_review(result)


def test_scoped_opt_in_and_legacy_receipts():
    def reject():
        with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
            agree(f, {"constraints": []}, a, b, confirm_alignment=lambda *_: pytest.fail("unexpected vote"))

    f, a, b = pair()
    reject()
    with rp.semantic_review():
        with rp.semantic_review(False):
            reject()
        result, _ = agree(f, {"constraints": []}, a, b, confirm_alignment=good)
        seal_review(result)
        assert rp.is_semantic(result)
    reject()
    f, a, b = inputs()
    legacy, _ = agree(f, {"constraints": []}, a, b, confirm_alignment=good)
    seal_review(legacy)
    with rp.semantic_review():
        validate_review(legacy)
        assert not rp.is_semantic(legacy)
        new, _ = agree(f, {"constraints": []}, a, b, confirm_alignment=good)
        seal_review(new)
        assert rp.is_semantic(new)


@pytest.mark.parametrize("verdict", ["uncertain", "different", "stale", "extra", "empty"])
def test_reject_unconfirmed_meaning(verdict):
    f, a, b = pair()
    b.update(goal="identify residence", relation="person to residence")
    calls = []

    def confirm(role, req):
        calls.append(role)
        vote = good(role, req)
        if verdict == "stale":
            return dict(vote, proposal_sha256="b" * 64)
        if verdict == "extra":
            return dict(vote, answer="any")
        if verdict == "empty":
            return {}
        return dict(vote, verdict=verdict)

    with rp.semantic_review(), pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        agree(f, {"constraints": []}, a, b, confirm_alignment=confirm)
    assert calls == ["fa"]


@pytest.mark.parametrize("text", ["Change Mira's birthplace", "What did Mira not write?", "Where was Mira born and raised?", "What is Mira's current address?"])
def test_no_strict_review_of_scope_or_actions(text):
    f, a, b = pair(text)
    with rp.semantic_review(), pytest.raises(SituationEncodingError):
        agree(f, {"constraints": []}, a, b, confirm_alignment=lambda *_: pytest.fail("unexpected review"))


@pytest.mark.parametrize("base", [{"capabilities": ["write"]}, {"constraints": ["only"]}, {"facts": {"source.name": "owner"}}, {"batch_restriction": "one"}])
def test_owner_limits(base):
    f, a, b = pair()
    with rp.semantic_review(), pytest.raises(SituationEncodingError):
        agree(f, {"constraints": [], **base}, a, b, confirm_alignment=lambda *_: pytest.fail("unexpected review"))
