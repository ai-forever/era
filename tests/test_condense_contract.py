"""The condensate states a shared precondition once and keeps every postcondition."""

from __future__ import annotations

from era.experience.condense_stage import CONDENSE_SYSTEM, _inherit_conditions

PRE_A = {"fact": "target stand", "op": "eq", "value": "Stand A"}
PRE_P = {"fact": "order parameters are available", "op": "eq", "value": True}


def _contract() -> dict:
    return {"schema": "beacon-v1", "address": {}, "pre": [], "post": [], "dependencies": [], "coverage": []}


def test_shared_preconditions_are_stated_once() -> None:
    contract = _contract()
    _inherit_conditions(
        contract, "art_1", {"pre": [PRE_A, PRE_P], "post": [{"id": "amount-accepted", "fact": "amount is accepted", "op": "eq", "value": True}]}
    )
    _inherit_conditions(contract, "art_2", {"pre": [PRE_A, PRE_P], "post": [{"id": "signed", "fact": "signature is accepted", "op": "eq", "value": True}]})
    assert [(c["fact"], c["value"]) for c in contract["pre"]] == [("target stand", "Stand A"), ("order parameters are available", True)]
    assert [c["id"] for c in contract["post"]] == ["art_1:amount-accepted", "art_2:signed"]


def test_a_different_precondition_is_kept() -> None:
    contract = _contract()
    _inherit_conditions(contract, "art_1", {"pre": [PRE_A], "post": []})
    _inherit_conditions(contract, "art_2", {"pre": [{**PRE_A, "value": "Stand B"}, PRE_A], "post": []})
    assert [c["value"] for c in contract["pre"]] == ["Stand A", "Stand B"]


def test_ids_keep_the_source_and_the_position() -> None:
    contract = _contract()
    _inherit_conditions(contract, "art_1", {"pre": [PRE_A], "post": [{"fact": "x", "op": "exists", "value": True}]})
    assert contract["pre"][0]["id"] == "art_1:0" and contract["post"][0]["id"] == "art_1:0"


def test_prompt_asks_for_the_language_of_the_inputs_and_placeholders() -> None:
    assert "language of the inputs" in CONDENSE_SYSTEM and "placeholder" in CONDENSE_SYSTEM
