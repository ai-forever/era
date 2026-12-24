"""V4 search. Do not equate admission, a choice, and ready execution."""

from copy import deepcopy
import json
import pytest

from era.core.situation_schema import DUAL_SCHEMA
from era.experience import address_search as search
from era.experience import beacon_slice
from era.experience.beacon import _choice_id
from era.experience.beacon_addressing import _task_addresses, _worker_guidance, resolve_address
from tests.test_beacon_selection import _card

pytest_plugins = ["tests.test_beacon_selection"]
from tests.test_method_review import _answer, _pair


def address(goal="prepare report", relation="inputs to result", terms=()):
    return dict(goal=goal, relation=relation, constraints=list(terms))


def query(*args, **kwargs):
    return dict(address(*args, **kwargs), encoding_evidence=dict(schema=DUAL_SCHEMA))


def catalogue(*values):
    return {str(i): dict(address=a, pre=[], dependencies=[]) for i, a in enumerate(values)}


@pytest.mark.parametrize(
    "goal,relation",
    [
        ("produce report", "inputs to result"),
        ("prepare report.", "input to result"),
        ("Produce REPORT.", "INPUTS TO RESULT."),
        ("prepare    report", "inputs to result"),
    ],
)
def test_symmetric_projected_key_never_rewrites_original(goal, relation):
    first, second = address(), address(goal, relation)
    for left, right in ((first, second), (second, first)):
        q = dict(query(), **left)
        m = catalogue(right)
        before = deepcopy((q, m))
        r = resolve_address(q, m)
        assert r["artifact_ids"] == ["0"] and r["basis"] == search.VERSION
        assert (q, m) == before
        assert r["alternatives"][0]["address"] == right


@pytest.mark.parametrize(
    "other",
    [
        address("do not prepare report"),
        address("prepare report USD"),
        address("prepare report 1."),
        address("prepare report.."),
        address("send report"),
        address("prepare weighted report"),
        address("calculate report"),
        address(relation="result to input"),
        address(relation="result to inputs"),
        address(relation="analysis of result"),
        address(terms=["channel:v1:forbidden:mail"]),
        address(terms=["channel:v1:required:mail"]),
        address(terms=["use the older edition"]),
    ],
)
def test_qualifications_never_relaxed(other):
    for left, right in ((address(), other), (other, address())):
        assert not resolve_address(dict(query(), **left), catalogue(right))["artifact_ids"]


def test_overlapping_words_not_authority_even_if_id_supplied():
    card = address("calculate weighted fuel volume")
    item = query("calculate unweighted fuel volume")
    for q in (item, dict(item, selected_address=_choice_id(card))):
        result = resolve_address(q, catalogue(card))
        assert not result["artifact_ids"] and result["scope_review_required"]
        assert not result["compatible_choices"]


def test_article_only_requires_offered_choice_and_preserves_input():
    q = query("prepare the report", terms=["local only"])
    m = catalogue(address(terms=["local only", "CSV"]), address(terms=["local only", "XML"]), address(terms=["remote"]))
    route, _ = _task_addresses(q, m)
    assert route["selection_required"] and route["state"] == "ambiguous"
    assert not route["artifact_ids"] and len(route["compatible_choices"]) == 2
    for i, card in m.items():
        choices = {route["route_id"]: _choice_id(card["address"])}
        answer, _ = _task_addresses({**q, "route_choices": choices}, m)
        assert answer["artifact_ids"] == ([i] if i != "2" else [])
        assert answer["score"] < 1
    assert not _task_addresses(dict(q, selected_address="f" * 64), m)[0]["artifact_ids"]


def test_too_many_alternatives_never_yield_truncated_list():
    r = resolve_address(query("prepare a report"), catalogue(*(address(terms=[str(i)]) for i in range(9))))
    assert not r["compatible_choices"] and r["scope_review_required"] and not r["artifact_ids"]


def test_collision_does_not_break_tie_by_signature():
    rows = {str(i): dict(title="Same", version=1) for i in range(2)}
    m = catalogue(address(), address("produce report"))
    q = dict(query(), facts={})
    answer, _ = _task_addresses(q, m)
    assert not answer["artifact_ids"] and answer["state"] == "ambiguous"
    guide = _worker_guidance(answer, q, rows, m, {}, [], items_left=2, tokens_left=5000)
    assert not guide["clarification"] and guide["scope_review_required"]


def test_shadow_returns_original_and_restores_mode_on_error():
    q = query("produce report")
    m = catalogue(address())
    with search.search_mode("legacy"):
        baseline = resolve_address(q, m)
    with pytest.raises(RuntimeError), search.search_mode("shadow") as changes:
        assert resolve_address(q, m) == baseline
        assert changes[0]["before"]["state"] == "unresolved" and changes[0]["after"]["ids"] == ["0"]
        raise RuntimeError
    assert search.current_mode() == "active"
    assert resolve_address(q, m)["artifact_ids"] == ["0"]
    with pytest.raises(ValueError), search.search_mode("other"):
        pass


def test_validated_v4_procedure_satisfies_real_runtime_checks(inventory):
    text = "Produce the report."
    encoded = _answer(text)
    encoded.update(goal="produce report.", relation="input to result")
    q = _pair(text, encoded, deepcopy(encoded))
    item = _card("A", fmt="csv")
    meta = json.loads(item["beacon_json"])
    meta["address"] = address()
    item["beacon_json"] = json.dumps(meta)
    inventory.cards = {"A": item}

    def run(facts, **kwargs):
        trace = {}
        selected = beacon_slice.slice_for("dispatch", situation={**q, "facts": facts}, trace=trace, **kwargs)
        return [r["id"] for r in selected], trace

    assert not run({"format": "xlsx"})[0]
    missing, trace = run({})
    assert not missing and trace["worker_guidance"]["conditional_previews"][0]["required_checks"][0]["fact"] == "format"
    snapshot = {}
    assert run({"format": "csv"}, capture_ranking=snapshot)[0] == ["A"]
    assert snapshot["search_version"] == search.VERSION
    with search.search_mode("legacy"):
        assert not run({"format": "csv"})[0]
        assert run({"format": "csv"}, ranking_snapshot=snapshot)[0] == ["A"]
    assert not run({"format": "xlsx"}, ranking_snapshot=snapshot)[0]
    with pytest.raises(ValueError, match="unknown_pinned_search_version"):
        run({}, ranking_snapshot=dict(snapshot, search_version="future"))
    snapshot.pop("search_version")
    assert not run({"format": "csv"}, ranking_snapshot=snapshot)[0]
    inventory.cards["A"]["retired"] = True
    assert not run({"format": "csv"})[0]


def _source_instruction(term="Use specification H-7", kind="specification", name="H-7"):
    from era.core.instruction_review import agree, seal_review
    from era.core.situation_fragments import TaskFragments
    from era.experience.beacon import normalize_situation

    text = "Compute the value. " + term.rstrip(".") + "."
    a = _answer(text, terms=[term])
    ref = a["constraint_evidence"][0]["fragment_id"]
    a.update(goal="calculate value", relation="inputs to result", requested_sources=[dict(kind=kind, name=name, fragment_id=ref)])
    q, _ = agree(TaskFragments(text, "owner"), normalize_situation({}), a, deepcopy(a))
    q["source_conflicts"] = {}
    seal_review(q)
    return normalize_situation(q)


def _named_card(term="use specification h-7.", kind="specification", name="H-7"):
    c = catalogue(address("calculate value", terms=[term]))["0"]
    c["pre"] = [dict(fact=f"source.{kind}.id", op="eq", value=name)]
    return c


@pytest.mark.parametrize("kind", ["specification", "protocol", "procedure", "standard"])
@pytest.mark.parametrize("stops", [True, False])
def test_source_period_outside_exact_reference_only(kind, stops):
    instruction = f"Use {kind} H-7"
    q = _source_instruction(instruction + ("." if stops else ""), kind)
    card = _named_card(instruction.casefold() + ("" if stops else "."), kind)
    before = deepcopy((q, card))
    with search.search_mode("legacy"):
        assert not resolve_address(q, {"v": card})["artifact_ids"]
    assert resolve_address(q, {"v": card})["artifact_ids"] == ["v"]
    assert (q, card) == before


@pytest.mark.parametrize(
    "term",
    [
        "use specification h-7..",
        "use specification h-7.txt.",
        "use specification ./h-7.",
        "use specification 'h-7.'",
        "use specification h-7. only",
        "use file h-7.",
        "use specification h-8.",
        "never use specification h-7.",
        "use specification 7.0.",
    ],
)
def test_final_period_cannot_alter_a_literal_or_name(term):
    q = _source_instruction()
    out = resolve_address(q, {"v": _named_card(term)})
    assert not out["artifact_ids"] and not out["compatible_choices"]


@pytest.mark.parametrize("case", ["wrong_case", "no_predicate", "different_op", "duplicate", "unbound", "dot_in_name", "name_is_path"])
def test_period_needs_both_source_and_contract(case):
    q = _source_instruction()
    card = _named_card()
    if case == "wrong_case":
        card["pre"][0]["value"] = "h-7"
    if case == "no_predicate":
        card["pre"] = []
    if case == "different_op":
        card["pre"][0]["op"] = "ne"
    if case == "duplicate":
        card["pre"].append(dict(card["pre"][0]))
    if case == "unbound":
        q = query("calculate value", terms=["use specification h-7"])
    if case == "dot_in_name":
        q["encoding_evidence"]["review"]["sources"][0]["name"] += "."
    if case == "name_is_path":
        q["encoding_evidence"]["review"]["sources"][0]["name"] = "H-7.txt"
    assert not resolve_address(q, {"v": card})["artifact_ids"]


def test_period_collision_and_different_predicates_do_not_grant_an_address():
    q = _source_instruction()
    cards = {"a": _named_card(), "b": _named_card("use specification h-7")}
    assert not resolve_address(q, cards)["artifact_ids"]
    cards["b"] = _named_card(name="h-7")
    assert not resolve_address(q, cards)["artifact_ids"]


def test_resolution_still_requires_evidence(inventory):
    q = _source_instruction()
    a = _card("A")
    meta = json.loads(a["beacon_json"])
    meta.update(_named_card())
    a["beacon_json"] = json.dumps(meta)
    inventory.cards = {"A": a}
    trace = {}
    assert not beacon_slice.slice_for("dispatch", situation=q, trace=trace)
    assert trace["worker_guidance"]["conditional_previews"][0]["required_checks"][0]["fact"] == "source.specification.id"
    assert not beacon_slice.slice_for("dispatch", situation=dict(q, facts={"source.specification.id": "H-8"}))
    assert len(beacon_slice.slice_for("dispatch", situation=dict(q, facts={"source.specification.id": "H-7"}))) == 1


@pytest.mark.parametrize("term", ["open file readme", "prepare literal alpha", "write file report.csv", "check identifier foo"])
def test_period_in_file_or_literal_goal_is_significant(term):
    q = query(term)
    assert not resolve_address(q, catalogue(address(term + ".")))["artifact_ids"]
