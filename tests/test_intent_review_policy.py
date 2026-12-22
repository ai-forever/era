"""Independent model fixtures for review policy, receipts and paired labels."""

from contextvars import Context
from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from era.core.fact_vocabulary import FACT_VOCABULARY_PROMPT, POLICY, canonical_pair, directed_fact
from era.core.instruction_review import agree, seal_review, validate_review
from era.core.read_policy import SINGLE_POLICY, current_policy, no_catalog_question, read_policy, simple_question, single_read
from era.core.situation_fragments import DUAL_POLICY, TaskFragments
from era.core.situation_schema import DUAL_SCHEMA, SituationEncodingError
from era.experience import beacon, memory_situation
from era.foundation.runtime_io import digest

QUESTION = "What is the publication year of Lighthouse?"
SCOPE = "reference-owner"


def raw(text=QUESTION, **change):
    ref = TaskFragments(text, SCOPE).items[0]["fragment_id"]
    result = dict(
        schema=DUAL_SCHEMA,
        action_fragment_id=ref,
        goal="Identify   Publication Year",
        relation="Book to publication year",
        constraints=[],
        constraint_evidence=[],
        requested_sources=[],
        coverage=[],
        subquestions=[],
        unresolved_discriminators=[],
    )
    return {**result, **change}


def resolve(mode, text=QUESTION, *, reading=None, second=None, calls=None, **options):
    if calls is None:
        calls = []

    def respond(role, tier, system, user, **parameters):
        assert FACT_VOCABULARY_PROMPT in system
        assert json.loads(user) == {"fragments": TaskFragments(text, SCOPE).items}
        assert not parameters["repair_json"]
        calls.append(role)
        primary = reading if reading is not None else raw(text)
        return deepcopy(second if role == "verifier" and second is not None else primary)

    with read_policy(mode), patch.object(memory_situation.llm, "ask_role_json", side_effect=respond):
        return memory_situation.resolve_situation(text, task_scope=SCOPE, **options)


def test_owner_policy_is_context_local_and_restored_even_on_exception():
    assert current_policy() == "dual"
    with read_policy("single"):
        with pytest.raises(RuntimeError), read_policy("selective"):
            assert current_policy() == "selective"
            assert Context().run(current_policy) == "dual"
            raise RuntimeError
        assert current_policy() == "single"
        with pytest.raises(ValueError, match="invalid_read_policy"), read_policy("unknown"):
            pytest.fail("invalid owner policy was accepted")
    assert current_policy() == "dual"


@pytest.mark.parametrize("mode", ["dual", "single", "selective"])
def test_role_count_and_round_trip(mode):
    calls = []
    result = resolve(mode, calls=calls)
    assert calls == (["fa", "verifier"] if mode == "dual" else ["fa"])
    assert not result["allow_fallback"]
    assert beacon.normalize_situation(json.loads(json.dumps(result))) == result
    assert (result["goal"], result["relation"]) == ("identify publication year", "book to publication year")
    proof = result["encoding_evidence"]
    review = proof["review"]
    assert review["fa"] == digest(raw())
    assert review["action"]["source_quote"] == QUESTION
    if mode == "dual":
        assert proof["claim_policy"] == DUAL_POLICY and "verifier" in review
        assert not single_read(result)
    else:
        assert single_read(result) and proof["claim_policy"] == SINGLE_POLICY
        assert "verifier" not in review and review["mode"] == mode and review["vocabulary"] == POLICY
        assert review["reading"]["goal"] == raw()["goal"]


@pytest.mark.parametrize(
    "text",
    [
        "What is the title according to Willow?",
        "What is the title per Grove?",
        "What is the title using Arbor?",
        "What is the title without Grove?",
        "What is the title except the cancelled version?",
        "What should I delete?",
        "Where can I access public documents?",
        "Who approved the transfer?",
        "Which edition is current?",
        "When was the version revoked?",
        "Which team owns both orders?",
        "Who owns Cedar or Birch?",
        "What are Cedar and Birch?",
        "What did Cedar tell Birch?",
        "Who owns Cedar? Do not use any public record.",
        "Who owns Cedar if the transfer is pending?",
        "What is the title not the author?",
        "What is the title from Base?",
        "What is the title via Catalog?",
        "Кто ответственный по данным каталога?",
        "Какая версия была отменена?",
        "Кто может удалить заявку?",
        "Кто не является владельцем?",
        "Кто автор согласно справочнику?",
        "Кто автор, если использовать архив?",
        "What is the title\u200b?",
        "Whаt is the title?",  # mixed script
        "Give me the title.",
    ],
)
def test_unreported_risk_in_original_is_independent_of_fa(text):
    assert not simple_question(text)
    calls = []
    with pytest.raises(SituationEncodingError, match="single_read_requires_review") as refused:
        resolve("single", text, calls=calls)
    assert refused.value.response_sha256 == digest([raw(text)])
    assert calls == ["fa"] and refused.value.catalog_evidence is None
    calls.clear()
    result = resolve("selective", text, calls=calls)
    assert calls == ["fa", "verifier"] and not single_read(result)


@pytest.mark.parametrize(
    "options",
    [
        {"constraints": ["internal documents only"]},
        {"capabilities": ["write"]},
        {"batch_restriction": "batch_identity_unresolved"},
        {"facts": {"source.document.id": "catalog"}},
        {"facts": {"batch.status": "cancelled"}},
        {"facts": {"shipment.approved_serial": 11}},
    ],
)
def test_owner_risk_needs_second_reading(options):
    with pytest.raises(SituationEncodingError, match="single_read_requires_review"):
        resolve("single", **options)
    calls = []
    result = resolve("selective", calls=calls, **options)
    assert calls == ["fa", "verifier"] and not single_read(result)
    for k, v in options.items():
        assert result[k] == v


@pytest.mark.parametrize("field", ["coverage", "constraints", "source", "uncertainty", "subquestion", "action", "different_target", "empty"])
def test_extra_reading_obligations_cannot_be_dropped(field):
    row = raw()
    fid = row["action_fragment_id"]
    if field == "coverage":
        row["coverage"] = [dict(item="year", fragment_id=fid)]
    elif field == "constraints":
        row.update(constraints=["year"], constraint_evidence=[dict(constraint="year", fragment_id=fid)])
    elif field == "source":
        row["requested_sources"] = [dict(kind="app", name="Lighthouse", fragment_id=fid)]
    elif field == "uncertainty":
        row["unresolved_discriminators"] = [dict(feature="year", fragment_id=fid)]
    elif field == "subquestion":
        row["subquestions"] = [dict(goal="identify author", relation="book to author", constraints=[], fragment_id=fid)]
    elif field == "action":
        row["goal"] = "send book"
    elif field == "different_target":
        row["relation"] = "book to publication date"
    elif field == "empty":
        row.update(goal="", relation="")
    with pytest.raises(SituationEncodingError, match="single_read_requires_review"):
        resolve("single", reading=row)
    calls = []
    with patch.object(memory_situation, "_source_exclusions", return_value=({}, [])):
        result = resolve("selective", reading=row, calls=calls)
    assert not single_read(result) and calls == ["fa", "verifier"]


@pytest.mark.parametrize(
    "field",
    [
        "goal",
        "relation",
        "mode",
        "source_quote",
        "fake_verifier",
        "policy",
        "scope",
        "task",
        "fa",
        "decision_sha256",
        "reading",
        "vocabulary",
        "sources",
        "coverage",
        "constraints",
        "allow_fallback",
        "capabilities",
        "batch_restriction",
        "extra_proof",
    ],
)
def test_resealed_single_mutations_rejected(field):
    result = resolve("single")
    proof = result["encoding_evidence"]
    review = proof["review"]
    if field == "goal":
        result["goal"] = "identify author"
    elif field == "relation":
        result["relation"] = "document to publication year"
    elif field == "mode":
        review["mode"] = "selective"
    elif field == "source_quote":
        review["action"]["source_quote"] = "What is the title?"
    elif field == "fake_verifier":
        review["verifier"] = review["fa"]
    elif field == "policy":
        proof["claim_policy"] = DUAL_POLICY
    elif field in {"scope", "task"}:
        proof[field + "_sha256"] = digest("another")
    elif field in {"fa", "decision_sha256", "vocabulary"}:
        review[field] = digest("another")
    elif field == "reading":
        review["reading"]["goal"] = result["goal"]
    elif field in {"sources", "coverage"}:
        review[field] = ["another"]
    elif field in {"constraints", "capabilities"}:
        result[field] = ["mandatory"]
    elif field == "allow_fallback":
        result["allow_fallback"] = True
    elif field == "batch_restriction":
        result["batch_restriction"] = "batch_identity_unresolved"
    elif field == "extra_proof":
        proof["source_conflict_evidence"] = []
    seal_review(result)
    with pytest.raises(ValueError):
        beacon.normalize_situation(result)


def test_disagreement_does_not_invoke_public_catalog_or_synthesize_an_answer():
    calls = []
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as err:
        resolve("dual", second=raw(goal="identify author", relation="book to author"), calls=calls)
    assert calls == ["fa", "verifier"] and err.value.catalog_evidence is None
    assert err.value.disagreement_fields == ("goal", "relation")


@pytest.mark.parametrize("verdict", ["equivalent", "uncertain", "different"])
def test_whole_pair_paraphrase_requires_two_independent_confirmations(verdict):
    fa = raw()
    verifier = raw(goal="determine year of publication", relation="book to year of publication")
    votes = []

    def confirm(role, review):
        assert review["payload"]["action"]["source_quote"] == QUESTION
        assert sorted([digest(fa), digest(verifier)]) == review["payload"]["readings"]
        votes.append(role)
        return dict(proposal_sha256=review["proposal_sha256"], verdict=verdict if role == "verifier" else "equivalent")

    def decide():
        return agree(TaskFragments(QUESTION, SCOPE), {"constraints": []}, fa, verifier, confirm_alignment=confirm)

    if verdict == "equivalent":
        state, _ = decide()
        seal_review(state)
        validate_review(state)
        proposal = state["encoding_evidence"]["review"]["alignment"]
        assert proposal["policy"].endswith(POLICY)
        assert proposal["options"][1]["goal"] == verifier["goal"]
        proposal["options"][1]["relation"] = "book to year of creation"
        seal_review(state)
        with pytest.raises(SituationEncodingError):
            validate_review(state)
    else:
        with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
            decide()
    assert votes == ["fa", "verifier"]


@pytest.mark.parametrize(
    "relation",
    [
        "publication year to book",
        "book to proposed publication year",
        "book to former publication year",
        "book to publication year from archive",
        "book not to publication year",
        "film to publication year",
        "book to publication year or author",
        "book to actual publication year",
        "book rejected to publication year",
        "book to publication year after review",
    ],
)
def test_overlap_never_permits_reopening_changed_role_or_qualifier(relation):
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree"):
        agree(TaskFragments(QUESTION, SCOPE), {"constraints": []}, raw(), raw(relation=relation), confirm_alignment=lambda *_: pytest.fail("unsafe vote"))


def test_canonical_pair_compares_both_coordinates_and_keeps_unknown_links():
    expected = ("identify publication year", "book to publication year")
    for goal in ("IDENTIFY Publication Year", "determine book publication year", "find year of publication"):
        assert canonical_pair(goal, "  BOOK to year of   publication ") == expected
    assert canonical_pair(*expected) == expected
    for goal, relation in [
        ("cancel publication year", "book to publication year"),
        ("determine previous date", "book to previous date"),
        ("determine publication year", "year to book"),
        ("determine author", "book to publication year"),
        ("determine year", "book to year and month"),
        ("determine year", "unknown to year"),
    ]:
        assert not directed_fact(goal, relation)
        assert canonical_pair(goal, relation) == (goal, relation)
    assert simple_question("Кто автор книги Парус?")


@pytest.mark.parametrize(
    "text,subject,attribute",
    [
        ("Who composed Aurora?", "song", "composer"),
        ("Where did Meteor land?", "probe", "landing location"),
        ("When was Riverstone published?", "book", "publication date"),
        ("To whom did Artisans dedicate the mural?", "mural", "dedicatee"),
        ("Whom did Summit choose as its spokesperson?", "festival", "spokesperson"),
        ("By how much did the Alpine Bank raise its reserves?", "fund", "increment"),
        ("With whom did the Birch Quartet record the album?", "band", "collaborator"),
        ("Until when is the Ridge reserved for repairs?", "trail", "reservation end date"),
        ("Кто автор книги Парус?", "book", "author"),
    ],
)
def test_factual_grammar_with_one_subject_does_not_require_a_service(text, subject, attribute):
    pair = raw(text, goal=f"identify {attribute}", relation=f"{subject} to {attribute}")
    assert no_catalog_question(text)
    assert single_read(resolve("single", text, reading=pair))


def test_catalog_suppression_is_distinct_from_single_reader_permission():
    text = "When did Maple close its branch?"
    assert no_catalog_question(text) and not simple_question(text)
    calls = []
    with pytest.raises(SituationEncodingError, match="independent_readings_disagree") as err:
        resolve(
            "selective",
            text,
            reading=raw(text, goal="identify date", relation="branch to date"),
            second=raw(text, goal="identify person", relation="branch to person"),
            calls=calls,
        )
    assert calls == ["fa", "verifier"] and err.value.catalog_evidence is None
    assert not no_catalog_question("Which account is visible in Ledger?")
    assert not no_catalog_question("What is the balance according to the portal?")


def test_unrecognized_fa_shape_cannot_be_upgraded_to_success():
    broken = raw()
    broken["action_fragment_id"] = "not-a-fragment"
    with pytest.raises(SituationEncodingError, match="unknown_situation_fragment") as err:
        resolve("single", reading=broken)
    assert err.value.response_sha256 == digest([broken])


def test_legacy_dual_receipts_reopen_without_synthesizing_new_evidence():
    f = TaskFragments(QUESTION, SCOPE)
    first, second = raw(), raw(goal="determine publication year")
    result, _ = agree(
        f, {"constraints": []}, first, second, confirm_alignment=lambda role, req: dict(proposal_sha256=req["proposal_sha256"], verdict="equivalent")
    )
    review = result["encoding_evidence"]["review"]
    receipt = review["alignment"]
    receipt.pop("policy")
    policy = "independent-read-paraphrase-v1"
    request = dict(
        policy=policy,
        scope_sha256=f.scope_sha256,
        task_sha256=f.task_sha256,
        action=review["action"],
        options=receipt["options"],
        readings=sorted([review["fa"], review["verifier"]]),
    )
    receipt["proposal_sha256"] = digest(request)
    vote = dict(proposal_sha256=digest(request), verdict="equivalent")
    receipt["confirmations"] = {role: digest([policy, role, vote]) for role in ("fa", "verifier")}
    seal_review(result)
    assert not single_read(beacon.normalize_situation(result))
    receipt["confirmations"].pop("verifier")
    seal_review(result)
    with pytest.raises(SituationEncodingError):
        beacon.normalize_situation(result)
