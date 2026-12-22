"""Positive and negative controls for selection, grants and bound instruction evidence."""

from __future__ import annotations

import hashlib
import json

import pytest

from era.core.card_contract import create_reviewed_version, RELEVANCE_POLICY
from era.core.situation_fragments import TaskFragments
from era.core.situation_scope import conflicting_source_id
from .compat_v2 import task_facts
from era.experience import long_experience as docs
from era.experience.borrows import _visible_guidance
from era.retrieval.query_selection import select_query
from era.storage import fts


@pytest.mark.parametrize("quote", ["Amount (17.40)", "Amount -17.40", "Сумма − 17,40", "Amount USD -17.40"])
def test_negative_sign_is_part_of_amount(quote: str) -> None:
    assert not task_facts.supports(17.4, quote, "payment.amount")
    assert task_facts.supports(-17.4, quote, "payment.amount")


@pytest.mark.parametrize(
    "value,text,field,expected",
    [
        (2**60 + 1, f"Serial: {2**60}.", "batch.serial", False),
        (2**60, f"Serial: {2**60}.", "batch.serial", True),
        ("qR7Z", "Machine code QR7Z", "machine", False),
        ("qR7Z", "Machine code qR7Z", "machine", True),
        (True, "Archive access is granted", "archive.available", True),
        (True, "Archive access is not granted", "archive.available", False),
        (True, "The archive is irrelevant. Access to a room is granted.", "archive.available", False),
        (True, "Доступ к архиву предоставлен", "archive.available", True),
        (True, "Доступ к архиву запрещён", "archive.available", False),
        (True, "File provided", "file.exists", False),
        ("Roma", "Move from Roma to Delft", "shipping.destination", False),
        ("Delft", "Move from Roma to Delft", "shipping.destination", True),
    ],
)
def test_role_and_identity(value: object, text: str, field: str, expected: bool) -> None:
    assert task_facts.supports(value, text, field) is expected


def test_claim_decision_uses_all_evidence_and_resists_relabelling() -> None:
    fragments = TaskFragments("Prior fee 41.\nCurrent fee 56.", "order")
    field = "payment.amount"
    conditions = [{"fact": field, "op": "exists", "value": True}]
    proposals = [{"fact": field, "value": n, "fragment_id": p["fragment_id"]} for n, p in zip([41, 56], fragments.items)]

    def verified(options: list[dict]) -> list[dict]:
        return task_facts.verify_claims(fragments, conditions, {"schema": task_facts.TASK_FACT_SCHEMA, "facts": options})

    assert verified(proposals) == verified(proposals[::-1])
    (row,) = verified(proposals)
    assert row["value"] == 56
    assert task_facts.verify_source(fragments.task_text, row["source"], 56, field)
    assert not task_facts.verify_source(fragments.task_text, row["source"], 56, "unrelated")
    with pytest.raises(task_facts.TaskFactError):
        verified([proposals[1]] * 64 + [proposals[0]])


def test_disjoint_source_id_and_substitution() -> None:
    request = [("file", "summary.csv", {"fragment_id": "f"})]
    cond = {"fact": "source.file.id", "op": "eq", "value": "staff.csv"}
    assert conflicting_source_id(cond, request)
    assert not conflicting_source_id({**cond, "op": "in", "value": ["staff.csv", "summary.csv"]}, request)


def test_deadline_is_visible_when_only_channel_is_covered() -> None:
    from .test_method_review import paired

    times = paired("Отправьте отчёт в Telegram сегодня.", terms=["в Telegram"], times=["сегодня"])["coverage"]
    assert times == ["сегодня"]
    guidance = _visible_guidance({"missing_coverage": sorted(times)}, "example", 0)
    assert guidance["ready_to_execute"] is False
    assert guidance["missing_coverage"] == ["сегодня"]
    assert paired("The report was already sent today.")["coverage"] == []


@pytest.mark.parametrize("semantic", [False, True])
@pytest.mark.parametrize(
    "stem,prior,current,question",
    [
        ("store packets for", "2 hours", "3 hours", "Store packets for 3 hours instead of 2 hours."),
        ("хранить заявки", "5 часов", "6 часов", "Хранить заявки 5 часов. Заменить 5 часов на 6 часов."),
        ("copy manifests", "from west to east", "from east to west", "Copy manifests from west to east. Correction: copy manifests from east to west."),
        ("copy manifests", "from west to east", "from east to west", "Copy manifests. Source: east. Destination: west."),
    ],
)
def test_active_intent_applies_to_both_selectors(stem: str, prior: str, current: str, question: str, semantic: bool) -> None:
    cards = []
    proposals = {}
    for aid, phrase in zip(("old", "active"), (prior, current)):
        topic = stem + " " + phrase
        anchor = stem.split()[1]
        condition = {"id": "check_" + aid, "category": "environment_capability", "fact": aid, "op": "eq", "value": True, "check": "Confirm " + anchor}
        card = create_reviewed_version(
            {
                "id": aid,
                "version": 1,
                "title": "Reviewed " + anchor,
                "body": topic + ". Use after checking.",
                "beacon": {"address": {"goal": stem, "relation": "apply", "constraints": [phrase]}},
                "status": "accepted",
                "accepted": True,
                "dependencies": [],
            },
            conditions=[condition],
            relevance={"policy": RELEVANCE_POLICY, "anchors": [anchor], "coverage_terms": {"intent": [topic]}},
            reviewer="review",
            rationale="Action and material are applicable together.",
        )
        proposals[aid] = {
            "version": card["version"],
            "body_sha256": hashlib.sha256(card["body"].encode()).hexdigest(),
            "coverage": [question],
            "body_quote": topic + ".",
            "reason": "Candidate",
        }
        cards.append(card)
    fa = {"active": proposals["active"]}
    verifier = {"active": {**proposals["active"], "reason": "The corrected requirement is current."}}
    if semantic:
        # A conflicting independent reading blocks delivery even when both
        # cards would individually pass the host capability checks.
        conflict = select_query(cards, question, capabilities=["old", "active"], semantic_selection=(proposals, verifier))
        assert conflict["outcome"] == "independent_readings_disagree"
        assert not conflict["materials"]
        inputs = {"semantic_selection": (fa, verifier)}
    else:
        assert not select_query(cards, question, capabilities=["old", "active"])["materials"]
        inputs = {"address": {"goal": stem, "relation": "apply", "constraints": [current]}}
    for budget in (None, 50000):
        selection = select_query(cards, question, capabilities={"old": True, "active": True}, budget=budget, **inputs)
        assert [card["id"] for card in selection["materials"]] == ["active"]
        assert selection["status"] == "ready"
        assert not select_query(cards, question, capabilities={"old": True, "active": False}, budget=budget, **inputs)["materials"]


def test_read_grant_reissued_only_for_provable_whole_section() -> None:
    body = "Chapter\n" + "語" * 12000
    conditions = "Important " + "x" * 1300
    original = {
        "source_section": {"part_index": 0},
        "body": body,
        "preconditions": conditions,
        "experience": {"sha256": docs.digest(body), "chars": len(body), "conditions_sha256": docs.digest(conditions), "complete_body": True},
    }
    pointer = docs.verified_pointer(original)
    assert pointer["preview_end"] == len(body) and pointer["conditions_complete"]
    assert "derived_from" in pointer and "derived_from" not in original["experience"]
    assert pointer["section_index_sha256"] == docs.digest(json.dumps(docs.chunks(body), ensure_ascii=False))
    with pytest.raises(ValueError, match="incomplete"):
        docs.verified_pointer({**original, "preconditions": conditions[:1200]})


def test_changed_page_elsewhere_is_not_accepted_as_original() -> None:
    lease = {"sha256": "a", "chars": 3, "section_index_sha256": docs.digest("[]")}
    row = {"sha256": "a", "chars": 3, "sections_json": "[]", "live_sha256": "a"}
    docs._check_registered_index(row, lease)
    with pytest.raises(ValueError):
        docs._check_registered_index({**row, "live_sha256": "b"}, lease)
    with pytest.raises(ValueError):
        docs._check_registered_index({**row, "sections_json": "[ ]"}, lease)


def test_unicode_search_limits_only_eligible_rows() -> None:
    class Page:
        def __init__(self, rows: list[dict]):
            self.rows = rows

        def fetchall(self) -> list[dict]:
            return self.rows

    class Store:
        def execute(self, sql: str, params: list) -> Page:
            assert "ORDER BY id" in sql
            return Page([{"id": f"{n:04d}", "body": "пример документа"} for n in range(263) if f"{n:04d}" > params[-1]][:256])

    results = fts.candidates(Store(), "ПРИМЕР", eligible=lambda item: int(item["id"]) >= 260, limit=1)
    assert [row["id"] for row in results] == ["0260"]
