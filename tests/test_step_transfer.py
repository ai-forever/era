"""Owner-pinned evidence tests, from the original skill to independent execution."""

import copy
import hashlib

import pytest

from era.core.card_contract import canonical_json, digest, validate_query_catalog
from era.hosts.step_transfer import assess_step_use, bind_step_request, build_step_catalog

from tests.test_memory_manifest import _review


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _case(n=1):
    _, manifest = _review(n)
    cards, rows, observations = [], {}, {}
    for i, decision in enumerate(manifest["reviews"]):
        key = decision["id"]
        text = f"Inspect parcel №{i}."
        body = text + "\nDispatch the parcel."
        card = dict(id=key, version=1, title=f"Dispatch {key}", body=body, status="accepted", kind="skill")
        cards.append(card)
        decision.update(
            source_sha256=digest(card),
            conditions=[dict(id="station", category="environment_capability", fact="station", op="eq", value=True, check="Check the station.")],
        )
        run = f"training-{i}"
        obs = dict(
            execution_id=run,
            source_sha256=digest(card),
            verifier="observer",
            trace_sha256=digest(["trace", run]),
            events=["scan", "check", "send"],
            checks={"label": "passed", "size": "passed", "sent": "failed"},
        )
        observations[run] = obs
        rows[key] = dict(
            approved=True,
            source_sha256=digest(card),
            execution_id=run,
            observation_sha256=digest(obs),
            steps=[
                dict(start=0, end=len(text), actions=["scan", "check"], checks=["label", "size"], standalone=True),
                dict(start=len(text) + 1, end=len(body), actions=["send"], checks=["sent"], standalone=True),
            ],
        )
    raw = canonical_json(dict(schema="era-card-export-v1", snapshot_id="sample", cards=cards)).encode()
    manifest["source_sha256"] = _sha(raw)
    plan = dict(schema="era-step-plan-v1", source_sha256=_sha(raw), manifest_sha256=digest(manifest), verifier="observer", reviews=rows)
    return raw, manifest, plan, observations


def _build(raw, manifest, plan, observations, *, pin=None):
    before = copy.deepcopy((manifest, plan, observations))
    result = build_step_catalog(raw, manifest, plan=plan, plan_sha256=digest(plan) if pin is None else pin, observations=observations, as_of=100)
    assert (manifest, plan, observations) == before
    catalog, index = result
    assert index["catalog_sha256"] == digest(catalog)
    assert {c["id"] for c in validate_query_catalog(catalog, now=101)["cards"]} == set(index["materials"])
    return result


def _seal(response):
    response["response_sha256"] = digest({k: v for k, v in response.items() if k != "response_sha256"})
    return response


def _request(n=1, *, case=None):
    catalog, index = _build(*(case or _case(n)))
    materials = [
        dict(id=c["id"], version=c["version"], body=c["body"], body_sha256=_sha(c["body"].encode()), diagnostic_only=False, applicability="TRUE")
        for c in catalog["cards"]
    ]
    reply = dict(query_id="q", catalog_sha256=digest(catalog), status="ready" if materials else "abstain", valid_until=300, deadline=200, materials=materials)
    return _seal(reply), index


def _bind(reply, index, **overrides):
    args = dict(
        execution_id="evaluation",
        worker_input="Task\n" + "\n".join(m["body"] for m in reply["materials"]),
        delivered=[{"id": m["id"], "text": m["body"]} for m in reply["materials"]],
        index_sha256=digest(index),
        now=110,
    )
    return bind_step_request(reply, index, **{**args, **overrides})


def _journal(binding):
    return dict(
        execution_id="evaluation",
        binding_sha256=digest(binding),
        worker_input_sha256=binding["worker_input_sha256"],
        trace_sha256=digest("evaluation trace"),
        verifier="observer",
        events=["scan", "unrelated", "check"],
        checks={"label": "passed", "size": "passed"},
    )


def _assess(binding, index, journal, **overrides):
    params = dict(binding_sha256=digest(binding), observation_sha256=digest(journal), verifier="observer")
    return assess_step_use(binding, index, journal, **{**params, **overrides})


def test_project_only_independently_confirmed_steps():
    case = _case()
    catalog, index = _build(*case)
    assert _build(*case) == (catalog, index)
    (card,) = catalog["cards"]
    assert card["version"] == 2 and card["body"] == "Inspect parcel №0."
    assert card["query_contract"]["conditions"][0]["fact"] == "station"
    assert card["catalog_admission"]["lesson_receipt"]
    assert index["held"]["parcel-0"][0]["state"] == "postcondition_failed"
    assert index["materials"][card["id"]]["steps"][0]["indices"] == [0, 1]
    assert "Dispatch the parcel." not in canonical_json(catalog)


@pytest.mark.parametrize("reason", ["no_plan", "not_approved", "no_observation", "no_steps", "context", "unknown", "failure", "order", "unreviewed"])
def test_no_eligible_excerpt_never_restores_the_original(reason):
    raw, manifest, plan, observations = _case()
    row = plan["reviews"]["parcel-0"]
    obs = observations["training-0"]
    if reason == "no_plan":
        plan["reviews"].clear()
    elif reason == "not_approved":
        row["approved"] = False
    elif reason == "no_observation":
        observations.clear()
    elif reason == "no_steps":
        row["steps"].clear()
    elif reason == "context":
        row["steps"][0]["standalone"] = False
    elif reason == "unknown":
        del obs["checks"]["size"]
    elif reason == "failure":
        obs["checks"]["size"] = "failed"
    elif reason == "order":
        obs["events"].reverse()
    elif reason == "unreviewed":
        manifest["reviews"][0]["admission"]["accepted"] = False
        plan["manifest_sha256"] = digest(manifest)
    row["observation_sha256"] = digest(obs)
    catalog, index = _build(raw, manifest, plan, observations)
    assert not catalog["cards"] and not index["materials"]
    assert "parcel-0" in index["held"]


@pytest.mark.parametrize("fault", ["plan", "manifest", "source", "observer", "reviewer", "execution", "card", "trace", "bounds", "overlap", "repeated_check"])
def test_reject_unbound_training_artifacts(fault):
    raw, manifest, plan, obs = _case()
    row = plan["reviews"]["parcel-0"]
    pin = None
    if fault == "plan":
        pin = digest("another plan")
    elif fault == "manifest":
        manifest["revision"] = "replacement"
    elif fault == "source":
        plan["source_sha256"] = digest("different export")
    elif fault == "observer":
        obs["training-0"]["verifier"] = "other"
    elif fault == "reviewer":
        plan["verifier"] = "OWNER"
        obs["training-0"]["verifier"] = "OWNER"
        row["observation_sha256"] = digest(obs["training-0"])
    elif fault == "execution":
        obs["training-0"]["execution_id"] = "different"
    elif fault == "card":
        row["source_sha256"] = digest("different card")
    elif fault == "trace":
        obs["training-0"]["trace_sha256"] = digest("different trace")
    elif fault == "bounds":
        row["steps"][0]["start"] = True
    elif fault == "overlap":
        row["steps"][1]["start"] = 1
    elif fault == "repeated_check":
        row["steps"][0]["checks"] *= 2
    with pytest.raises(ValueError, match="unbound_step_plan|invalid_host_observation|invalid_step_source|unbound_training_observation|invalid_step_evidence"):
        _build(raw, manifest, plan, obs, pin=pin)


def test_empty_delivery_has_no_observed_use():
    reply, index = _request()
    reply.update(status="abstain", materials=[])
    bound = _bind(_seal(reply), index)
    with pytest.raises(ValueError, match="step_request_binding_failure"):
        _bind(reply, index, worker_input="   ")
    assert bound["materials"] == []
    assert _assess(bound, index, _journal(bound))["groups"] == {}


@pytest.mark.parametrize(
    "fault", ["index", "query", "catalog", "expired", "deadline", "execution", "body", "version", "duplicate", "unknown", "diagnostic", "status"]
)
def test_reject_mismatched_response_or_stale_delivery(fault):
    reply, index = _request()
    item = reply["materials"][0]
    options = {}
    if fault == "index":
        options["index_sha256"] = digest("different index")
    elif fault == "query":
        reply["query_id"] = "other"
    elif fault == "catalog":
        reply["catalog_sha256"] = digest("another catalog")
    elif fault == "expired":
        reply["valid_until"] = 110
    elif fault == "deadline":
        options["now"] = 200
    elif fault == "execution":
        options["execution_id"] = ""
    elif fault == "body":
        item["body"] += " Extra."
        item["body_sha256"] = _sha(item["body"].encode())
    elif fault == "version":
        item["version"] += 1
    elif fault == "duplicate":
        reply["materials"].append(copy.deepcopy(item))
    elif fault == "unknown":
        item["applicability"] = "UNKNOWN"
    elif fault == "diagnostic":
        item["diagnostic_only"] = True
    elif fault == "status":
        reply["status"] = "needs_clarification"
    if fault != "query":
        _seal(reply)
    with pytest.raises(ValueError, match="step_request_binding_failure|step_material_mismatch|ineligible_step_material|unmatched_step_input"):
        _bind(reply, index, **options)


def test_actual_worker_input_must_include_all_materials_in_the_selected_order():
    reply, index = _request(2)
    a, b = reply["materials"]
    with pytest.raises(ValueError, match="missing_step_input"):
        _bind(reply, index, worker_input=b["body"] + a["body"])
    with pytest.raises(ValueError, match="unmatched_step_input"):
        _bind(reply, index, delivered=[{"id": a["id"], "text": a["body"]}])


@pytest.mark.parametrize(
    "events, checks, expected",
    [
        (["check", "scan"], {"label": "passed", "size": "passed"}, "not_observed"),
        (["scan", "check"], {"label": "passed"}, "postcondition_unknown"),
        (["scan", "check"], {"label": "passed", "size": "unknown"}, "postcondition_unknown"),
        (["scan", "check"], {"label": "unknown", "size": "failed"}, "postcondition_failed"),
        (["scan", "open", "check"], {"label": "passed", "size": "passed"}, "confirmed"),
    ],
)
def test_postconditions_and_order_are_both_required(events, checks, expected):
    response, index = _request()
    binding = _bind(response, index)
    journal = {**_journal(binding), "events": events, "checks": checks}
    (group,) = _assess(binding, index, journal)["groups"].values()
    assert group["state"] == expected


def test_repeated_operation_requires_separate_action_and_duplicate_advice_counts_once():
    raw, manifest, plan, observations = _case(2)
    for i, row in enumerate(plan["reviews"].values()):
        row["steps"][0]["actions"] = ["scan", "scan"]
        if i:
            row["steps"][0]["checks"].reverse()
        obs = observations[row["execution_id"]]
        obs["events"] = ["scan", "scan"]
        row["observation_sha256"] = digest(obs)
    reply, index = _request(case=(raw, manifest, plan, observations))
    bound = _bind(reply, index)
    journal = _journal(bound)
    (partial,) = _assess(bound, index, journal)["groups"].values()
    assert partial["state"] == "not_observed"
    journal["events"].append("scan")
    before = copy.deepcopy((bound, index, journal))
    result = _assess(bound, index, journal)
    assert _assess(bound, index, journal) == result
    assert (bound, index, journal) == before
    (group,) = result["groups"].values()
    assert group["state"] == "confirmed" and group["indices"] == [0, 3]
    assert len(group["candidates"]) == 2
    assert not result["authorizes_action"] and result["causal_attribution"] == "not_established"


@pytest.mark.parametrize("fault", ["binding", "index", "input", "journal", "execution", "verifier", "unowned", "trace", "training_trace"])
def test_use_requires_separate_bound_host_observation(fault):
    response, index = _request()
    bound = _bind(response, index)
    journal = _journal(bound)
    pins = {}
    if fault == "binding":
        journal["binding_sha256"] = digest("another request")
    elif fault == "index":
        index["plan_sha256"] = digest("another plan")
    elif fault == "input":
        journal["worker_input_sha256"] = digest("different prompt")
    elif fault == "journal":
        pins["observation_sha256"] = digest(journal)
        journal["events"].append("changed")
    elif fault == "execution":
        journal["execution_id"] = "another run"
    elif fault == "verifier":
        journal["verifier"] = "different"
    elif fault == "unowned":
        journal["verifier"] = pins["verifier"] = ""
    elif fault == "trace":
        journal["trace_sha256"] = "invalid"
    elif fault == "training_trace":
        journal["trace_sha256"] = index["materials"][bound["materials"][0]]["training_trace"]
    with pytest.raises(ValueError, match="unbound_step_observation|invalid_host_observation|invalid_host_verifier|training_trace_cannot_prove_transfer"):
        _assess(bound, index, journal, **pins)
