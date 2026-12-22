"""External workers, independent FA calls and restart-safe admission."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import pytest

from era.core.card_contract import digest
from era.core import worker_report as contract
from era.experience import worker_context
from era.foundation import worker_frame
from era.hosts.query_fa import QueryFABackend
from era.hosts.step_transfer import build_step_catalog
from era.models import llm
from era.retrieval.query_request import prepare_selection

from . import test_network_receipt_recovery as lab
from . import test_query_reconciliation as read_lab
from .test_step_transfer import _case

profile = lab.profile
QUOTE = "parcel sealed"


def _item(**changes):
    item = dict(
        type="procedure",
        when="station online",
        goal="dispatch",
        action="scan parcel",
        result="seal applied",
        check="inspect seal",
        limits="station only",
        evidence=QUOTE,
        status="observed_success",
    )
    return {**item, **changes}


@pytest.mark.parametrize("kind", contract.POSITIVE_TYPES)
def test_requested_form_is_parseable_and_deduplicates_before_admission(kind):
    binding = contract.context_id("team", "s", "task", "agent")
    request = contract.request(binding)
    item = _item(type=kind)
    assert set(request["required_per_item"]) == set(item)
    proposals = contract.proposals(dict(context_id=binding, items=[item, item]), binding, QUOTE)
    assert len(proposals) == 1 and QUOTE not in proposals[0]
    assert contract.proposals(dict(context_id=binding, items=[]), binding, "") == []


@pytest.mark.parametrize(
    "item",
    [
        _item(type="failure"),
        _item(status="failed"),
        _item(status="pending"),
        _item(action=""),
        _item(evidence="missing"),
        _item(extra="other"),
        _item(evidence="x"),
    ],
)
def test_hold_unsupported_input(item):
    with pytest.raises(ValueError):
        contract.proposals(dict(context_id="x", items=[item]), "x", QUOTE)


def test_quote_must_be_an_observation_and_context_must_match():
    obj = dict(context_id="x", items=[_item()])
    with pytest.raises(ValueError, match="context_mismatch"):
        contract.proposals(obj, "another", QUOTE)
    with pytest.raises(ValueError, match="evidence"):
        contract.proposals(obj, "x", QUOTE, observations=["unrelated tool"])
    assert contract.proposals(obj, "x", "", observations=[QUOTE])


def test_atomic_observed_steps_preserve_individual_checks_and_unknown_is_not_exported():
    raw, manifest, plan, observations = _case()
    obs = observations["training-0"]
    row = next(iter(plan["reviews"].values()))
    for verdict, count in (("passed", 2), ("failed", 1), ("unknown", 1)):
        obs["checks"]["sent"] = verdict
        row["observation_sha256"] = digest(obs)
        kwargs = dict(plan=plan, plan_sha256=digest(plan), observations=observations, as_of=100)
        catalog, index = build_step_catalog(raw, manifest, atomic_steps=True, **kwargs)
        assert len(catalog["cards"]) == len(index["materials"]) == count
        assert all(len(m["steps"]) == 1 for m in index["materials"].values())
        assert len(build_step_catalog(raw, manifest, **kwargs)[0]["cards"]) == 1
        assert all("Dispatch the parcel." not in c["body"] for c in catalog["cards"] if count == 1)


def _worker(sid, task="t", agent="fa", condition="seal the parcel"):
    return worker_context.task_scope(
        dict(session_id=sid, project_id="p"),
        dict(
            task_id=task,
            agent_id=agent,
            envelope={"done_criteria": condition, "text": "PRIVATE_ORIGINAL"},
            situation={"goal": "dispatch", "facts": {"open": True}},
            borrow_id="b",
            slice=dict(artifacts=[dict(id="prior", version=3)]),
        ),
    )


def test_durable_frame_shared_by_model_calls_and_json_repair(monkeypatch):
    calls = []
    transport = SimpleNamespace(model_for=lambda *args: "test")
    monkeypatch.setattr(llm, "require_role_transport", lambda: transport)
    monkeypatch.setattr(llm, "_call_model", lambda model, system, user, *args, **kw: calls.append(user) or ("bad" if len(calls) == 1 else '{"ok":true}'))
    from era.storage import database

    monkeypatch.setattr(database, "log", lambda *args: None)
    monkeypatch.setattr(llm, "_mark_json_failure", lambda *a: None)
    row = dict(id="t", agent_id="fa")
    with _worker("s"):
        anchor = worker_frame.current()
        with worker_context.report_scope(row, "fa", QUOTE, "done"):
            revision = worker_context.revision()
            for role in ("fa", "verifier", "judge", "judge", "judge"):
                assert llm.ask_role_json(role, "fast", "[TEST]", '{"fragments":[]}')["ok"]
        assert worker_frame.current() == anchor
        with worker_context.report_scope(row, "fa", QUOTE, "done"):
            assert worker_context.revision() == revision
        with worker_context.report_scope(row, "fa", "different", "done"):
            assert worker_context.revision() != revision
        with pytest.raises(ValueError):
            with worker_context.report_scope(row, "other", "", ""):
                pytest.fail()
        with pytest.raises(ValueError):
            worker_frame.attach("", "another-task")
    assert len(calls) == 6 and len(set(calls)) == 1
    frame = json.loads(calls[0])["era_worker_context"]["frame"]
    assert frame["context_id"] == anchor["context_id"] and frame["worker_claim"] == "done"
    assert frame["criterion"] == "seal the parcel" and frame["delivered"] == [["prior", 3]]
    assert "PRIVATE_ORIGINAL" not in calls[0] and not worker_context.revision()


def test_no_cross_worker_or_conversation_carry():
    def invoke(sid):
        with _worker(sid, condition="password=private"):
            current = worker_frame.current()
            assert "private" not in worker_frame.attach("verify")
            current["worker_id"] = "modified"
            return worker_frame.current()["worker_id"]

    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(invoke, ["first", "second"] * 10))
    assert len(set(ids)) == 2 and ids == ids[:2] * 10
    assert worker_frame.attach("verify") == "verify"


def test_repeated_fa_turn_does_not_lose_the_earliest_tool():
    trace = [{"kind": "tool", "tool": "step" + str(i), "observation": str(i)} for i in range(12)]
    with worker_context.execution_scope({"id": "fa"}, {"task_id": "t"}, "", trace, []):
        assert worker_frame.current()["reported_journal"]["index"][0] == [1, "step0", "reported"]


def _selection(sid="s", revision=3, task_sid=None):
    task = dict(
        task_id="t",
        task_key="k",
        session_id=task_sid or sid,
        intent_sha256=digest("intent"),
        context_revision=revision,
        queries=1,
        deadline=time.time() + 180,
        environment_revision="env",
        limits=dict(max_queries=4, max_response_budget=6000, max_total_response_tokens=None),
    )
    req = dict(
        session_id=sid,
        task_key="k",
        question=read_lab.QUESTION,
        context_revision=revision,
        deadline=time.time() + 90,
        response_budget=6000,
        host_observation_refs=[],
        parent_query_id=None,
        clarification_id=None,
        intent={},
        address=None,
        worker_claims={},
    )
    old = dict(
        query_id="old", question_sha256=digest("old"), material_manifest=[{"id": "x"}], clarifications=[], context_revision=1, environment_revision="env"
    )
    ops = SimpleNamespace(dialogue=lambda *args: [(old, dict(question="prior question"))])
    return prepare_selection(task, dict(evidence_refs=[], facts={}, capabilities={}), req, digest(req), "job", time.time(), ops, ops)[0]["selection_context"]


def test_all_six_query_turns_receive_context_without_cross_votes(tmp_path):
    ctx = _selection()
    assert ctx["worker_context_id"] == _selection(revision=4)["worker_context_id"] != _selection("other")["worker_context_id"]
    with pytest.raises(ValueError, match="worker_task_mismatch"):
        _selection(task_sid="other")
    path, cards = read_lab._case(tmp_path)
    fn, calls = read_lab._reader(cards)
    result = QueryFABackend(path, completion=fn, max_turns=6).select(question=read_lab.QUESTION, selection_context=ctx)
    trace = result["fa_trace"]
    assert len(calls) == 6 and len(trace["turns"]) == 6
    for request in calls:
        data = json.loads(request["messages"][0]["content"])
        public = data["payload"]["request"] if "proposal_sha256" in data else data
        sent = public["selection_context"]
        assert sent["worker_context_id"] == ctx["worker_context_id"]
        assert sent["dialogue"][0]["question"] == "prior question" and "session_id" not in sent
    assert all(t["worker_context_revision_sha256"] == trace["worker_context_revision_sha256"] for t in trace["turns"])


@lab.pytestmark
def test_external_open_report_three_judges_and_replay(profile, monkeypatch):
    create, _, transport = profile
    owner = create()
    seed = owner.dispatch("client", lab._report(lab._task(owner, "seed"), n=1))
    assert seed["candidates"][0]["novelty"] == "new" and not seed["candidates"][0]["panel_called"]
    assert "votes_accept" not in seed["candidates"][0]
    responses, original = [], transport.complete

    def capture(request, **kwargs):
        responses.append(request["messages"])
        return original(request, **kwargs)

    monkeypatch.setattr(transport, "complete", capture)
    scope = dict(namespace="team", session="external", task="external-contract")
    opened = owner.dispatch(
        "client", dict(scope, action="open", text="Prepare audit", done_criteria="check the seal", class_hint="dispatch", deadline=time.time() + 540)
    )
    request = opened["experience_request"]
    assert request["schema"] == "era-positive-v1"
    owner.dispatch("client", dict(scope, action="query"))
    msg = lab._report(scope)
    msg.pop("experience_candidates")
    msg.update(journal="A" * 1400 + QUOTE + "B" * 1400, positive_experience=dict(context_id="wrong", items=[_item()]))
    with pytest.raises(lab.RequestError, match="experience_context_mismatch"):
        owner.dispatch("client", msg)
    msg["positive_experience"]["context_id"] = request["context_id"]
    receipt = owner.dispatch("client", msg)
    assert receipt["state"] == "completed" and len(receipt["admitted"]) == 1
    panel = [m[1]["content"] for m in responses if "[JUDGE]" in m[0]["content"]]
    assert len(panel) == 3
    frames = [json.loads(p.split("ERA_WORKER_CONTEXT_V1")[-1].split("\n", 1)[1]) for p in panel]
    assert frames[0] == frames[1] == frames[2] and frames[0]["context_id"] == request["context_id"]
    assert QUOTE in frames[0]["worker_evidence_claims"].values()
    count = len(responses)
    assert create().dispatch("client", msg) == receipt and len(responses) == count
