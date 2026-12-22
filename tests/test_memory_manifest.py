"""A single review file has one hash regardless of the number of admitted versions."""

import hashlib
import json

from era.core.card_contract import validate_query_catalog
from era.hosts import memory_admission as admission


def _review(count):
    cards, reviews = [], []
    for i in range(count):
        name = f"parcel-{i}"
        card = {
            "id": name,
            "version": 1,
            "title": f"Dispatch {name}",
            "body": f"Dispatch {name} and check its tracking number.",
            "status": "accepted",
            "beacon": {"address": {"goal": "dispatch", "relation": "apply", "constraints": [name]}},
        }
        cards.append(card)
        evidence = {k: {"approved": True, "evidence_ref": name} for k in ("provenance", "rights", "cohort", "validity")}
        reviews.append(
            dict(
                id=name,
                source_version=1,
                source_sha256=admission.digest(card),
                disposition="migrate",
                admission=dict(accepted=True, **evidence),
                conditions=[],
                relevance={"policy": admission.RELEVANCE_POLICY, "anchors": ["dispatch"], "coverage_terms": {"intent": ["dispatch"]}},
                rationale="Checked dispatch steps",
            )
        )
    source = json.dumps(dict(schema="era-card-export-v1", snapshot_id="sample", cards=cards)).encode()
    manifest = dict(
        schema=admission.MANIFEST_SCHEMA,
        revision="sample",
        reviewer="owner",
        source_sha256=hashlib.sha256(source).hexdigest(),
        reviews=reviews,
        eligible_versions={card["id"]: 1 for card in cards},
    )
    return source, manifest


def test_manifest_pin_computed_once_per_build(monkeypatch):
    source, manifest = _review(3)
    digest = admission.digest
    hashes = []

    def count(value):
        result = digest(value)
        if value == manifest:
            hashes.append(result)
        return result

    monkeypatch.setattr(admission, "digest", count)
    for revision in ("first", "second"):
        manifest["revision"] = revision
        expected = digest(manifest)
        result = admission.build_catalog(source, manifest, as_of=100)
        assert validate_query_catalog(result, now=101)["admitted_count"] == 3
        assert result["review_manifest_sha256"] == expected
        assert {card["catalog_admission"]["review_manifest_sha256"] for card in result["cards"]} == {expected}
        assert hashes == [expected]
        hashes.clear()
