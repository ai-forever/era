"""The observation scope is provable without inventing facts about a reader."""

from copy import deepcopy
import hashlib
import json

import pytest

from era.core import fact_binding
from era.experience import beacon, practice
from era.foundation import config
from era.hosts import advice_scope

WHEN = "A question concerns this same event and its participants, within the scope of the account."
FEE = "question concerns the same fee reduction event and participants within the supplied account"
EXAMPLES = [
    (
        "The Norlink field lab",
        "half",
        "The Norlink field lab cut its fees by half.",
        "field lab",
        "fee reduction proportion",
        "By how much did the Norlink field lab cut its fees?",
        FEE,
        "",
    ),
    (
        "Harwell Savings Bank",
        "the county board",
        "Harwell Savings Bank signed a partnership with the county board.",
        "bank",
        "partnership counterparty",
        "With whom did Harwell Savings Bank sign a partnership?",
        "question concerns the same partnership signing within the scope of the supplied account",
        "bank signing partnership",
    ),
    (
        "The Dorton mayor's office",
        "Maro Dain",
        "The Dorton mayor's office appointed Maro Dain as its new head.",
        "mayor's office",
        "newly appointed head",
        "Whom did the Dorton mayor's office appoint as its new head?",
        "question concerns the same appointment within the supplied account",
        "appointing office",
    ),
    (
        "Maple House",
        "Zeta",
        "Maple House published Zeta.",
        "publisher",
        "publication title",
        "What did Maple House publish?",
        "question concerns the same publication within the supplied account",
        "",
    ),
]


def _setup(index=0, *, when=WHEN, extra=(), guard=None):
    subject, value, statement, kind, attribute, question, event, actor = EXAMPLES[index]
    body = "\n".join(
        [
            "Type: fact",
            "goal: Record a report",
            f"when: {when}",
            "action: Read",
            "result: The supplied account reports: " + statement,
            "check: Compared",
            "limits: Attributed",
            f"Evidence journal[0:{len(statement)}] SHA256: {hashlib.sha256(statement.encode()).hexdigest()}",
        ]
    )
    conditions = [dict(fact=guard or event, op="eq", value=True)]
    if actor:
        conditions.insert(0, dict(fact=actor, op="eq", value=subject))
    address = dict(goal="identify " + attribute, relation=kind + " to " + attribute, constraints=[])
    meta = beacon.validate_metadata(
        dict(
            schema="beacon-v1",
            address=address,
            pre=conditions + list(extra),
            post=[dict(id="reported", fact="statement is cited", op="eq", value=True)],
            dependencies=[],
        )
    )
    meta["claim"] = fact_binding.issue(body, dict(subject=subject, value=value, period="", polarity="positive"), meta)
    card = dict(
        id="ref",
        version=2,
        env="team",
        class_key="d",
        kind="знание",
        status=config.ST_VERIFIED,
        retired=False,
        title="Reported statement",
        body=body,
        beacon_json=json.dumps(meta),
    )
    scope = dict(
        env="team",
        denied=set(),
        facts={},
        sources=[],
        conflicts={},
        entries={},
        constraints=[],
        request=dict(class_key="d", refresh_snapshot=dict(versions={"ref": 2}, hashes={"ref": practice.content_hash(card)})),
    )
    task = dict(envelope=dict(text=question), situation=dict(address, facts={}))
    return card, scope, task


@pytest.mark.parametrize("index", range(len(EXAMPLES)))
def test_repeated_scope_guard_must_bind_to_real_question(index):
    card, scope, task = _setup(index)
    original = deepcopy((card, scope, task))
    assert not advice_scope.applicable(card, scope)
    assert advice_scope.applicable(card, scope, fact_task=task)
    assert (card, scope, task) == original
    assert advice_scope.applicable(card, scope, fact_task=task, statement=EXAMPLES[index][2])
    task["envelope"]["text"] = task["envelope"]["text"].replace(EXAMPLES[index][0].removeprefix("The "), "Other place")
    assert not advice_scope.applicable(card, scope, fact_task=task)


def test_neutral_record_context_allows_attribution_but_does_not_change_limits():
    when = "During review of the submitted account. This describes the observation only."
    card, scope, task = _setup(2, when=when)
    task["envelope"]["text"] = task["envelope"]["text"].replace("'", "’")
    assert advice_scope.applicable(card, scope, fact_task=task)
    scope["constraints"] = ["only the city register"]
    assert not advice_scope.applicable(card, scope, fact_task=task)


def test_relative_proportion_is_eligible_for_review_only_on_a_unit_neutral_lookup():
    card, scope, task = _setup()
    task["situation"].update(goal="identify fee reduction amount", relation="field lab to fee reduction amount")
    assert advice_scope.applicable(card, scope, fact_task=task)
    task["envelope"]["text"] = "By how many dollars did the Norlink field lab cut its fees?"
    assert not advice_scope.applicable(card, scope, fact_task=task)


@pytest.mark.parametrize("label", ["permission", "provenance verified", "account still open", "same source approved", "external status"])
def test_all_actual_requirements_survive(label):
    card, scope, task = _setup(extra=[dict(fact=label, op="eq", value=True)])
    for mode in ("", EXAMPLES[0][2]):
        for value in (None, False, True):
            scope["facts"] = {label: value} if value is not None else {}
            assert advice_scope.applicable(card, scope, fact_task=task, statement=mode) is (value is True)


@pytest.mark.parametrize(
    "query",
    [
        "By how much did the Norlink field lab raise its fees?",
        "By how much did the Norlink field lab cut its fees in 2024?",
        "By how much did the Norlink field lab cut its fees according to the handbook?",
        "Only when approved, by how much did the Norlink field lab cut its fees?",
    ],
)
def test_unrelated_event_period_or_obligation_is_not_equivalent(query):
    card, scope, task = _setup()
    task["envelope"]["text"] = query
    assert not advice_scope.applicable(card, scope, fact_task=task)


@pytest.mark.parametrize(
    "guard", [FEE + " and permission is granted", FEE.replace("fee reduction", "fee reduction verified"), FEE.replace("supplied account", "official registry")]
)
def test_no_recognition_of_other_conditions(guard):
    card, scope, task = _setup(guard=guard)
    assert not advice_scope.applicable(card, scope, fact_task=task)


def test_identity_cannot_override_existing_fact_or_read_ceiling():
    card, scope, task = _setup()
    scope["facts"][FEE] = False
    assert not advice_scope.applicable(card, scope, fact_task=task)
    scope["facts"] = {}
    scope["denied"].add("ref")
    assert not advice_scope.applicable(card, scope, fact_task=task)
    card, scope, task = _setup(when="Only use the primary register on the same event.")
    assert not advice_scope.applicable(card, scope, fact_task=task)
    card, scope, task = _setup()
    assert not advice_scope.applicable(card, scope, fact_task=task, statement="The Norlink field lab hired a director.")
