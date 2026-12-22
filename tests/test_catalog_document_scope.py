"""Verify the document read from the signed observation without changing the execution facts."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from era.core.situation_schema import valid_catalog_evidence
from era.experience import practice
from era.hosts import advice_scope
from tests import test_partial_task_recall as lab


@pytest.mark.parametrize("disagreement", [False, True])
@pytest.mark.parametrize("variant", ["original", "app", "route", "guard", "contrary", "stale", "missing", "unknown", "op", "unsigned", "changed"])
def test_scoped_signed_conditions(variant, disagreement):
    donor, receipt, events = lab._catalog_proof()
    (ref,) = lab._extract(donor, receipt, events)
    card = lab._card()
    card["body"] = donor["report"]["experience_candidates"][0]
    meta = json.loads(card["beacon_json"])
    meta["pre"] = [
        dict(fact="source.app.id", op="eq", value="billing" if variant != "app" else "storage"),
        dict(fact="public API catalogue endpoint", op="eq", value="GET /api_docs/api_descriptions" if variant != "route" else "GET /other"),
    ]
    if variant == "guard":
        meta["pre"].append(dict(fact="permission", op="eq", value=True))
    if variant == "unknown":
        meta["pre"][1]["fact"] = "endpoint allowed"
    if variant == "op":
        meta["pre"][1].update(op="exists", value=True)
    card["beacon_json"] = json.dumps(meta)
    req = lab._request(card)
    if disagreement:
        req.update(refresh_snapshot=dict(versions={}, hashes={}), catalog_snapshot={card["id"]: [card["version"], practice.content_hash(card)]})
    if variant == "missing":
        req.get("catalog_snapshot", req["refresh_snapshot"]["versions"]).clear()
    if variant == "stale":
        card["version"] += 1
    if variant == "changed":
        card["title"] += " changed"
    if variant == "unsigned":
        ref = dict(id=card["id"], version=card["version"])
    facts = {"source.app.id": "other"} if variant == "contrary" else {}
    scope = dict(env="shop", request=req, denied=set(), facts=facts, constraints=[], entries={})
    prior = deepcopy(scope)
    assert advice_scope.applicable(card, scope, ref) is (variant == "original")
    assert scope == prior


@pytest.mark.parametrize("readers", [[True, False], [False, True], [True, True], [False, False], [], [True], [True, 1], None])
def test_witness_requires_independent_readers(readers):
    proof = dict(app="billing", task_sha256="a" * 64, readers=readers)
    failure = dict(error_code="independent_readings_disagree", disagreement_fields=["sources"], catalog_evidence=proof)
    assert valid_catalog_evidence(failure) is (type(readers) is list and len(readers) == 2 and all(type(b) is bool for b in readers) and any(readers))
    assert not valid_catalog_evidence(dict(failure, disagreement_fields=["channels", "sources"]))
    assert not valid_catalog_evidence(dict(failure, catalog_evidence=dict(proof, task_sha256="x")))
