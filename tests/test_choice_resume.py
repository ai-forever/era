"""An address answer and the evidence it exposes survive different commit boundaries."""

import json
import time

import pytest

from . import test_network_receipt_recovery as lab
from .test_beta_choice_facts import CAPACITY, _readers
from .test_choice_multiple_fields import _seed

profile = lab.profile
pytestmark = lab.pytestmark


class Pause(Exception):
    pass


def _prepare(profile, monkeypatch):
    create, _, transport = profile
    owner = create().owner
    card = _seed(owner, transport, "audit", CAPACITY, 35, ["CSV"], "Prepare a CSV audit.", "Check the tank capacity before exporting the audit.")
    text = "Prepare the audit for a tank of capacity 37."
    reads = _readers(monkeypatch, transport, text, CAPACITY, 37)
    owner.open_task("check", text, deadline=time.time() + 540, class_hint="dispatch")
    initial = owner.query("check")
    prompt = initial["clarification"]
    answer = dict(clarification_id=prompt["clarification_id"], choice_id=prompt["choices"][0]["choice_id"])
    return owner, card, reads, initial["borrow_id"], answer


@pytest.mark.parametrize("cut", ["selected", "read", "event", "projected", "refreshed"])
@pytest.mark.parametrize("via_query", [True, False])
def test_resume_at_commit_boundary(profile, monkeypatch, cut, via_query):
    create, _, transport = profile
    owner, card, reads, borrow, answer = _prepare(profile, monkeypatch)
    service = owner.service
    method = dict(selected="_refresh", read="_stage", event="_event", projected="_save_task", refreshed="_refresh")[cut]
    original = getattr(service, method)

    def pause(*args, **kwargs):
        result = original(*args, **kwargs)
        if (
            (cut == "selected" and kwargs.get("intent_answer"))
            or (cut == "read" and args[0].startswith("autonomy-facts:"))
            or (cut == "event" and args[3] == "fact_projection")
            or (cut == "projected" and args[2]["fact_checks"][-1]["state"] == "projected")
            or (cut == "refreshed" and args[2].endswith(":refresh"))
        ):
            raise Pause
        return result

    monkeypatch.setattr(service, method, pause)
    with pytest.raises(Pause):
        owner.clarify_address("check", **answer)
    assert len(reads) == (0 if cut == "selected" else 2)
    calls = transport.counts
    resumed = create().owner
    response = resumed.query("check") if via_query else resumed.clarify_address("check", **answer)
    assert response["borrow_id"] == borrow
    assert [(a["id"], a["version"]) for a in response["artifacts"]] == [card]
    saved = resumed.service.session_task(resumed._sid(), "check")
    (step,) = saved["fact_checks"]
    assert step["state"] == "complete" and step["final_revision"] == response.get("revision")
    stage = resumed.service.db.execute("SELECT result FROM stages WHERE id=?", (step["operation"],)).fetchone()
    assert saved["situation"]["fact_evidence"][CAPACITY]["observed_at"] == json.loads(stage[0])["observed_at"]
    assert resumed.service.db.execute("SELECT count(*) FROM events WHERE task_key='check' AND kind='fact_projection'").fetchone()[0] == 1
    again = create().owner
    assert again.clarify_address("check", **answer)["artifacts"] == again.query("check")["artifacts"] == response["artifacts"]
    assert len(reads) == 2 and transport.counts == calls + (2 if cut == "selected" else 0)


def test_lost_fact_response_requires_owner_decision(profile, monkeypatch):
    create, _, transport = profile
    owner, _, reads, _, answer = _prepare(profile, monkeypatch)
    backend = owner.service.backend
    original = backend.ground_task_facts

    def lost(*args):
        original(*args)
        raise TimeoutError("transport response lost")

    monkeypatch.setattr(backend, "ground_task_facts", lost)
    with pytest.raises(TimeoutError):
        owner.clarify_address("check", **answer)
    count = transport.counts
    again = create().owner
    for attempt in (lambda: again.query("check"), lambda: again.clarify_address("check", **answer)):
        with pytest.raises(RuntimeError, match="fact_verification_unresolved_interrupt_task"):
            attempt()
    assert len(reads) == 2 and transport.counts == count
    assert again.status()["unresolved_operations"]
    again.interrupt_task("check")
    assert not again.status()["unresolved_operations"]
    with pytest.raises((ValueError, RuntimeError)):
        again.query("check")
