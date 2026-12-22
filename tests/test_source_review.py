"""Independent confirmation of a single, literal, mandatory input before lookup."""

from copy import deepcopy
import json
from unittest.mock import Mock, patch

import pytest

from era.core.instruction_review import agree, seal_review
from era.core.situation_fragments import TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.experience import beacon, memory_situation as situation
from era.foundation import config
from era.foundation.llm_errors import LLMNetworkError, LLMSchemaError
from era.foundation.runtime_io import digest
from era.models.codex_schema import check_local


def pair(text="Summarize records from Atlas.", name="Atlas", scope="one"):
    f = TaskFragments(text, scope)
    ref = f.items[0]["fragment_id"]
    a = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=f.items[-1]["fragment_id"],
        goal="summarize records",
        relation="inputs to result",
        coverage=[],
        constraints=[],
        constraint_evidence=[],
        unresolved_discriminators=[],
        requested_sources=[dict(kind="dataset", name=name, fragment_id=ref)],
        subquestions=[],
    )
    return f, a, dict(deepcopy(a), requested_sources=[])


def positive(req, name="Atlas"):
    return {
        "proposal_sha256": req["proposal_sha256"],
        "decision": "mandatory_input",
        "source_name": name,
        "source_kind": "dataset",
        "source_fragment_id": req["fragments"][0]["fragment_id"],
        "action_fragment_id": req["fragments"][-1]["fragment_id"],
    }


def card(aid, name):
    metadata = dict(
        schema=beacon.SCHEMA,
        address=dict(goal="summarize records", relation="inputs to result", constraints=[]),
        pre=[dict(fact="source.dataset.id", op="eq", value=name)],
        post=[dict(id="summary", fact="summary available", op="eq", value=True)],
        dependencies=[],
    )
    return dict(id=aid, status=config.ST_VERIFIED, version=7, beacon_json=json.dumps(metadata))


@pytest.mark.parametrize("swapped", [True, False])
@pytest.mark.parametrize(
    "text,name",
    [
        ("Summarize records from Atlas.", "Atlas"),
        ("The required dataset is Atlas. Summarize its records.", "Atlas"),
        ("Подготовьте сводку из набора Север 2025.", "Север 2025"),
    ],
)
def test_literal_source_confirmed_before_catalog_and_exclusions_retained(text, name, swapped):
    f, a, b = pair(text, name)
    if swapped:
        a, b = b, a
    original = deepcopy((a, b))
    calls = []
    ballots = []

    def respond(role, tier, system, user, **kwargs):
        assert not lookup.called and not kwargs["repair_json"]
        calls.append(role)
        spec = kwargs["response_format"]["json_schema"]
        if len(calls) <= 2:
            assert spec["name"] == "beacon_situation_encoding_v4"
            return a if role == "fa" else b
        assert spec["name"] == "era_mandatory_source_v1"
        request = json.loads(user)
        assert request["fragments"] == f.items
        binding = request["binding"]
        assert binding["readings_sha256"] == digest([digest(a), digest(b)])
        assert binding["restrictions"] == ["local only"]
        assert binding["action"] == f.resolve(f.items[-1]["fragment_id"])
        witness = dict(kind="dataset", name=name, **f.constraint_span(name, f.items[0]["fragment_id"]))
        if role == "fa":
            assert binding["source"] == witness
        else:
            assert "source" not in binding and "dataset" not in json.dumps(spec)
        assert binding["scope_sha256"] == f.scope_sha256 and binding["task_sha256"] == f.task_sha256
        assert request["proposal_sha256"] == digest([role, dict(binding, source=witness)])
        assert "mandatory_input" not in user and "artifacts" not in user
        ballots.append((system, request))
        result = positive(request, name)
        check_local(result, spec["schema"])
        return result

    with (
        patch.object(situation.db, "memory_rows") as lookup,
        patch.object(situation.weights, "effective_time", return_value=99.0),
        patch.object(situation.llm, "ask_role_json", side_effect=respond),
    ):
        lookup.return_value.active_addresses.return_value = [card("wrong", "Other"), card("ok", name), card("excluded", "Other")]
        result = situation.resolve_situation(text, task_scope="one", constraints=["Local only"], eligible_versions={"wrong": 7, "ok": 7})
    assert (a, b) == original
    assert calls == ["fa", "verifier", "fa", "verifier"]
    assert ballots[0][0] != ballots[1][0]
    assert {k: v for k, v in ballots[0][1]["binding"].items() if k != "source"} == ballots[1][1]["binding"]
    assert ballots[0][1]["proposal_sha256"] != ballots[1][1]["proposal_sha256"]
    assert result["source_conflicts"] == {"wrong": 7}
    proof = result["encoding_evidence"]
    assert proof["source_conflict_evidence"][0]["required_source_quote"] == "source.dataset.id"
    review = proof["review"]
    assert review["fa"] == digest(a) and review["verifier"] == digest(b)
    assert review["sources"] == [ballots[0][1]["binding"]["source"]]
    assert not result["allow_fallback"] and result["constraints"] == ["local only"]
    assert beacon.normalize_situation(json.loads(json.dumps(result))) == result


@pytest.mark.parametrize("mode", ["no_reviewer", "one", "both", "cross_role", "stale", "extra", "empty", "wrong", "drop", "case", "kind", "anchor", "action"])
@pytest.mark.parametrize("swapped", [True, False])
def test_unconfirmed_source_preserves_initial_disagreement(mode, swapped):
    f, a, b = pair("The input is Atlas. Summarize the records.")
    if swapped:
        a, b = b, a
    calls = []

    def respond(role, request):
        vote = positive(request)
        calls.append(vote)
        if mode == "both" or (mode == "one" and role == "verifier"):
            vote["decision"] = "clarify"
        elif mode == "cross_role":
            return calls[0]
        elif mode == "stale":
            vote["proposal_sha256"] = "a" * 64
        elif mode == "extra":
            vote["replacement"] = "other"
        elif mode == "empty":
            return None
        elif mode == "wrong":
            vote["decision"] = True
        elif mode == "drop":
            vote["decision"] = "omit"
        elif role == "verifier" and mode == "case":
            vote["source_name"] = "atlas"
        elif role == "verifier" and mode == "kind":
            vote["source_kind"] = "file"
        elif role == "verifier" and mode == "anchor":
            vote["source_fragment_id"] = vote["action_fragment_id"]
        elif role == "verifier" and mode == "action":
            vote["action_fragment_id"] = vote["source_fragment_id"]
        return vote

    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as exc:
        agree(f, {}, a, b, confirm_source=None if mode == "no_reviewer" else respond)
    assert exc.value.disagreement_fields == ("sources",)
    assert len(calls) == (0 if mode == "no_reviewer" else 2)


@pytest.mark.parametrize(
    "why", ["name", "kind", "occurrence", "two", "action", "coverage", "restriction", "channel", "unknown", "operation", "direction", "part"]
)
def test_competing_or_unresolved_claim_cannot_be_voted_away(why):
    f, a, b = pair("Atlas contains records. Summarize the records for Orion.")
    ref = f.items[0]["fragment_id"]
    anchor = f.items[1]["fragment_id"]
    if why == "name":
        b["requested_sources"] = [dict(kind="dataset", name="Orion", fragment_id=anchor)]
    elif why == "kind":
        b["requested_sources"] = [dict(kind="file", name="Atlas", fragment_id=ref)]
    elif why == "occurrence":
        f, a, b = pair("Summarize Atlas and compare Atlas.")
        a["requested_sources"][0]["fragment_id"] += "@1"
    elif why == "two":
        a["requested_sources"].append(dict(name="Orion", kind="dataset", fragment_id=anchor))
    elif why == "action":
        b["action_fragment_id"] = ref
    elif why == "coverage":
        b["coverage"] = [dict(item="for Orion", fragment_id=anchor)]
    elif why in ("restriction", "channel"):
        for reading in (a, b):
            reading["constraints"] = ["for Orion"]
            reading["constraint_evidence"] = [dict(constraint="for Orion", fragment_id=anchor)]
            if why == "channel":
                reading["constraint_evidence"][0].update(channel="Orion", mode="required")
    elif why == "unknown":
        for reading in (a, b):
            reading["unresolved_discriminators"] = [dict(feature="Orion", fragment_id=anchor)]
    elif why == "operation":
        b["goal"] = "discard records"
    elif why == "direction":
        b["relation"] = "result to inputs"
    else:
        for reading in (a, b):
            reading["subquestions"] = [dict(goal="check entries", relation="check to records", fragment_id=ref, constraints=[])]
    callback = Mock(side_effect=AssertionError("unexpected source or address vote"))
    for left, right in ((a, b), (b, a)):
        with pytest.raises(SituationEncodingError):
            agree(f, {}, left, right, confirm_source=callback, confirm_alignment=callback)
    callback.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "Read Atlas. A new task supersedes it. Summarize this.",
        "Use Atlas. Summarize the second atlas instead.",
        "Atlas was the source for the draft. For the final result send the report to Atlas.",
        "Вчера брали данные из Atlas. В новой задаче запретили Atlas.",
    ],
)
def test_nonlocal_or_repeated_context_witness_cannot_be_rebound(text):
    f, a, b = pair(text)
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        agree(f, {}, a, b, confirm_source=Mock(side_effect=AssertionError("unexpected vote")))


def test_separate_address_vote_and_source_vote_remain_mandatory():
    f, a, b = pair("Atlas is the folder for these records. Process the records and export the summary.")
    anchor = a["action_fragment_id"]
    for entry, role in ((a, "folder to records"), (b, "assistant for requester")):
        entry.update(goal="process folder records", relation=role)
        entry["coverage"] = [dict(item="export the summary", fragment_id=anchor)]
        entry["subquestions"] = [dict(goal="export summary", relation="inputs to result", constraints=[], fragment_id=anchor)]

    def choose(role, request):
        precise = next(option for option in request["payload"]["options"] if option["relation"] == "folder to records")
        return {"proposal_sha256": request["proposal_sha256"], "choice_sha256": precise["choice_sha256"]}

    with pytest.raises(SituationEncodingError) as failed:
        agree(f, {}, a, b, confirm_source=lambda role, req: None, confirm_alignment=choose)
    assert failed.value.disagreement_fields == ("relation", "sources")
    with pytest.raises(SituationEncodingError):
        agree(f, {}, a, b, confirm_source=Mock(side_effect=AssertionError("unexpected source vote")))
    result, sources = agree(f, {"constraints": []}, a, b, confirm_source=lambda role, req: positive(req), confirm_alignment=choose)
    seal_review(result)
    review = result["encoding_evidence"]["review"]
    assert review["alignment"]["method"] == "dual_confirmation" and review["source_review"]
    assert sources == [("dataset", "Atlas", f.resolve(f.items[0]["fragment_id"]))]
    assert beacon.normalize_situation(result)["relation"] == "folder to records"


def test_rejected_ballot_never_reaches_catalog_or_discloses_readings_in_error():
    f, a, b = pair()
    with (
        patch.object(situation.llm, "ask_role_json", side_effect=[a, b, {}, {}]),
        patch.object(situation, "_source_exclusions") as lookup,
        pytest.raises(SituationEncodingError, match="independent_readings_disagree") as err,
    ):
        situation.resolve_situation(f.task_text, task_scope="one")
    assert err.value.disagreement_fields == ("sources",)
    assert err.value.response_sha256 == digest([a, b])
    lookup.assert_not_called()


@pytest.mark.parametrize("known", ["Orion", "atlas", False, 9])
def test_context_source_cannot_be_replaced_by_two_positive_votes(known):
    f, a, b = pair()
    with (
        patch.object(situation.llm, "ask_role_json", side_effect=[a, b]) as calls,
        patch.object(situation, "_source_exclusions") as lookup,
        pytest.raises(SituationEncodingError, match="independent_readings_disagree") as rejected,
    ):
        situation.resolve_situation(f.task_text, task_scope="one", facts={"source.dataset.id": known})
    assert calls.call_count == 2 and rejected.value.disagreement_fields == ("sources",)
    lookup.assert_not_called()


@pytest.mark.parametrize("known", ["Atlas", None])
def test_matching_or_unknown_input_never_proves_access(known):
    f, a, b = pair()
    original = {"source.dataset.id": known, "authenticated": False}
    result, _ = agree(f, {"facts": deepcopy(original), "constraints": []}, a, b, confirm_source=lambda role, req: positive(req))
    seal_review(result)
    assert beacon.normalize_situation(result)["facts"] == original


@pytest.mark.parametrize(
    "text",
    [
        "Atlas is an optional input. Summarize the supplied records.",
        "Atlas was superseded by Orion. Summarize the active dataset.",
        "Never read Atlas. Summarize the provided records.",
        "Atlas is the destination. Summarize the local dataset.",
    ],
)
def test_one_false_confirmation_cannot_overrule_context(text):
    f, a, b = pair(text)

    def vote(role, req):
        if role == "fa":
            # A mistaken vote cannot edit the other reader's fragments or address.
            approved = positive(req)
            req["fragments"].clear()
            req["binding"]["address"]["goal"] = "replace records"
            return approved
        assert req["fragments"] == f.items and "source" not in req["binding"]
        assert req["binding"]["address"]["goal"] == "summarize records"
        return dict(proposal_sha256=req["proposal_sha256"], decision="clarify", source_name="", source_kind="", source_fragment_id="", action_fragment_id="")

    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as exc:
        agree(f, {}, a, b, confirm_source=vote)
    assert exc.value.disagreement_fields == ("sources",)


@pytest.mark.parametrize("failed_role", ["fa", "verifier"])
@pytest.mark.parametrize("failure", [LLMNetworkError, LLMSchemaError])
def test_transport_failure_never_becomes_a_ballot_or_automatic_retry(failed_role, failure):
    f, a, b = pair()
    calls = []
    interrupted = failure("interrupted")

    def respond(role, tier, system, user, **kwargs):
        calls.append(role)
        if len(calls) <= 2:
            return a if role == "fa" else b
        assert not kwargs["repair_json"]
        if role == failed_role:
            raise interrupted
        return positive(json.loads(user))

    with (
        patch.object(situation.llm, "ask_role_json", side_effect=respond),
        patch.object(situation, "_source_exclusions") as lookup,
        pytest.raises(failure) as exc,
    ):
        situation.resolve_situation(f.task_text, task_scope="one")
    assert exc.value is interrupted
    assert calls == ["fa", "verifier", "fa"] + (["verifier"] if failed_role == "verifier" else [])
    lookup.assert_not_called()


@pytest.mark.parametrize("mutation", ["kind", "role", "swap", "coverage", "goal", "restrictions", "task", "allow_fallback"])
def test_confirmation_is_bound_on_readback_even_after_outer_reseal(mutation):
    f, a, b = pair()
    original, _ = agree(f, {"constraints": []}, a, b, confirm_source=lambda role, req: positive(req))
    seal_review(original)
    result = beacon.normalize_situation(original)
    review = result["encoding_evidence"]["review"]
    if mutation == "kind":
        review["sources"][0]["kind"] = "file"
    elif mutation == "role":
        review["source_review"]["verifier"] = deepcopy(review["source_review"]["fa"])
    elif mutation == "swap":
        review["fa"], review["verifier"] = review["verifier"], review["fa"]
    elif mutation == "coverage":
        result["coverage"] = ["atlas"]
    elif mutation == "goal":
        result["goal"] = "erase records"
    elif mutation == "restrictions":
        result["constraints"] = ["offline"]
    elif mutation == "task":
        other, x, y = pair(scope="another")
        alternate, _ = agree(other, {"constraints": []}, x, y, confirm_source=lambda role, req: positive(req))
        review["source_review"] = alternate["encoding_evidence"]["review"]["source_review"]
    else:
        result["allow_fallback"] = True
    seal_review(result)
    with pytest.raises(SituationEncodingError):
        beacon.normalize_situation(result)
