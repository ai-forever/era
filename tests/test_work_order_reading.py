"""A declaration is a task restriction, not a way to narrow a user's safety requirements."""

from __future__ import annotations

from copy import deepcopy
import pytest
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.experience import memory_situation as enc, work_order as orders


def sample(text, suffix):
    fragments = TaskFragments(text, "unit")
    i = fragments.items[0]["fragment_id"]
    row = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=i,
        goal="identify depth m",
        relation="canal to depth m",
        constraints=[suffix],
        constraint_evidence=[dict(constraint=suffix, fragment_id=i)],
        requested_sources=[],
        coverage=[],
        subquestions=[],
        unresolved_discriminators=[],
    )
    return fragments, row


def test_response_style_only():
    text = "For the canal depth in m, give a number only."
    f, r = sample(text, "number only")
    with orders.owner_request(text, observation_lookup=True):
        assert not orders.project_response_style(f, r)["constraints"]
        assert r["constraints"] == ["number only"]
        another = deepcopy(r)
        another["constraint_evidence"][0]["mode"] = "required"
        assert orders.project_response_style(f, another) == another
    assert orders.project_response_style(f, r) == r


@pytest.mark.parametrize("suffix", ["only a signed source", "with approval", "via email", "number only if authorized", "using signed records"])
def test_other_requirements_never_removed(suffix):
    text = "Report canal depth, " + suffix + "."
    f, r = sample(text, suffix)
    with orders.owner_request(text, observation_lookup=True):
        assert orders.project_response_style(f, r) == r
        assert orders.agree_on_field(f, r, r) is None


def order():
    return orders.WorkOrder("Compute dry mass", "inputs to result", "D-M", 3, "measure", 2, 40, -9, 80, "Calculate dry mass in grams.")


@pytest.mark.parametrize("deny", [True, False])
def test_declared_readings_require_two_approvals_and_exact_revision(monkeypatch, deny):
    o = order()
    text = o.prompt(o.rule + " Input 3 and 7.")
    votes = []

    def vote(role, *a, **kw):
        votes.append(role)
        return {"decision": "incompatible" if deny and role == "verifier" else "faithful", "basis": "checked"}

    monkeypatch.setattr(orders.llm, "ask_role_json", vote)
    with orders.owner_request(text, order=o):
        if deny:
            with pytest.raises(SituationEncodingError) as err:
                enc.resolve_situation(text, task_scope="owner")
            assert len(err.value.response_sha256) == 64
        else:
            row = enc.resolve_situation(text, task_scope="owner")
            assert row["constraints"] == ["use specification d-m"]
            assert row["goal"] == o.goal.casefold() and row["facts"] == {}
        assert votes == ["fa", "verifier"]
    assert orders.declared_readings(TaskFragments(text, "owner")) is None
    with pytest.raises(ValueError):
        with orders.owner_request(text.replace("revision 3", "revision 2"), order=o):
            pass
    with pytest.raises(ValueError):
        with orders.owner_request(o.prompt("other"), order=o):
            orders.declared_readings(TaskFragments(o.prompt("other"), "owner"))
    assert any(q.get("value") == o.rule_sha256 for q in o.proposal()["pre"])


def test_declared_work_never_carries_grades():
    fields = dict(
        goal="Compute sum",
        relation="inputs to result",
        standard="ABC",
        operator="tool",
        revision=1,
        domain=dict(min_length=2, max_length=8, min_value=0, max_value=10),
    )
    for k in ("artifact_id", "expected", "answer", "output", "id", "weight"):
        with pytest.raises(ValueError):
            orders.WorkOrder.from_fields(dict(fields, **{k: "bogus"}))
    for revision in (-1, True, 0):
        with pytest.raises(ValueError):
            orders.WorkOrder.from_fields(dict(fields, revision=revision))
    with pytest.raises(ValueError):
        orders.WorkOrder.from_fields(dict(fields, domain=dict(fields["domain"], min_value=30)))


def test_body_and_beacon_are_bound_for_typing_without_inventing_observations(monkeypatch):
    from hashlib import sha256

    req = order()
    raw = "Type: procedure\nwhen: Use specification D-M revision 3 with measure\naction: " + req.rule + "\nlimits: apply only under " + req.rule_sha256
    checks = []

    def vote(role, subject, packet, schema):
        assert role == "fa" and schema == "era_order_typing_v5"
        proposal = packet["proposed_artifact"]
        assert proposal["body"] == raw and proposal["body_sha256"] == sha256(raw.encode()).hexdigest()
        assert proposal["beacon"] == req.proposal()
        assert proposal["beacon"]["observations"] == []
        assert packet["applicability_definitions"]["input.matches_schema"]["min_length"] == req.min_length
        checks.append(1)
        return {"decision": "incompatible" if len(checks) > 1 else "faithful", "basis": "checked"}

    monkeypatch.setattr(orders, "_review", vote)
    with orders.owner_request(req.prompt(req.rule), order=req):
        assert orders.proposed_type(raw)["beacon"] == req.proposal()
        with pytest.raises(ValueError, match="incompatible_work_order"):
            orders.proposed_type(raw)
    assert len(checks) == 2


@pytest.mark.parametrize(
    "decision,conflict,basis,valid",
    [
        ("faithful", "none", "supported", True),
        ("incompatible", "none", "supported", False),
        ("incompatible", "task", "wrong purpose", False),
        ("faithful", "evidence", "wrong output", False),
        ("faithful", "none", "   ", False),
        ("faithful", None, "partial", False),
    ],
)
def test_evidence_first_fa_keeps_veto(monkeypatch, decision, conflict, basis, valid):
    def answer(role, tier, system, request, **kw):
        assert role == "fa" and kw["repair_json"] is False
        form = kw["response_format"]["json_schema"]["schema"]
        assert list(form["properties"]) == form["required"] == ["basis", "conflict", "decision"]
        assert form["additionalProperties"] is False
        return dict(decision=decision, basis=basis, **({"conflict": conflict} if conflict else {}))

    monkeypatch.setattr(orders.llm, "ask_role_json", answer)
    if valid:
        assert orders._review("fa", "Verify.", {}, "era_order_typing_v5")["decision"] == decision
    else:
        with pytest.raises(ValueError, match="incompatible_work_order"):
            orders._review("fa", "Verify.", {}, "era_order_typing_v5")


def test_calendar_schema_opt_in_and_bound_to_current_question_only():
    text = "What amount was reported by the Spring depot?"
    assert not orders.calendar_convention(text)
    with pytest.raises(ValueError):
        with orders.owner_request(text, season_field=True):
            pass
    with orders.owner_request(text, observation_lookup=True, season_field=True):
        assert "seasonal catalogue" in orders.calendar_convention(text)
        assert "before the issuer" in orders.calendar_convention(text)
        assert "valid one, i.e. one not withdrawn" in orders.calendar_convention(text)
        assert text not in orders.calendar_convention(text)
        assert not orders.calendar_convention(text + " changed")
        with orders.owner_request(text, observation_lookup=True):
            assert not orders.calendar_convention(text)
        assert orders.calendar_convention(text)
    assert not orders.calendar_convention(text)


@pytest.mark.parametrize("field", ["goal", "relation", "standard", "operator"])
@pytest.mark.parametrize("invalid", [None, 1, [], {}])
def test_non_text_order_fields_are_validation_errors(field, invalid):
    fields = vars(order()).copy()
    fields["domain"] = {k: fields.pop(k) for k in ("min_length", "max_length", "min_value", "max_value")}
    fields[field] = invalid
    with pytest.raises(ValueError, match="invalid_work_order_types"):
        orders.WorkOrder.from_fields(fields)
