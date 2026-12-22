"""Scoped evidence projection is additive. The owner's full source remains immutable."""

from copy import deepcopy
from hashlib import sha256

import pytest

from era.core.card_contract import digest
from era.retrieval.delivery_scope import project_delivery
from era.retrieval.delivery_scope import external_worker_prompt, grounded_worker_step


def example(*, partial=True):
    question = "Which label should be used?"
    quote = "Use the green label."
    body = quote + (" Archive the attachment." if partial else "")
    hashed = sha256(body.encode()).hexdigest()
    card = dict(id="label", version=2, body=body, beacon={"post": [{"id": "p1"}]})
    row = dict(id="label", version=2, body_sha256=hashed, coverage=[question], body_quote=quote, reason="Supports the requested action.")
    material = dict(id="label", version=2, body_sha256=hashed, coverage=[question], body=body, diagnostic_only=False, applicability="TRUE", role="answer")
    reply = dict(query_id="q1", catalog_sha256=digest([card]), question_sha256=digest(question), status="ready", materials=[material])
    reply["response_sha256"] = digest(reply)
    decision = dict(action="select", selections=[row])
    trace = dict(query_id="q1", catalog_sha256=reply["catalog_sha256"], decision=decision, readings={name: deepcopy(decision) for name in ("fa", "verifier")})
    return reply, trace, {"label": card}, question


@pytest.mark.parametrize("partial", [True, False])
def test_projection(partial):
    reply, trace, cards, question = example(partial=partial)
    before = deepcopy((reply, trace, cards))
    [view] = project_delivery(reply, trace, cards, question=question)
    assert (reply, trace, cards) == before
    assert view["quote"] == "Use the green label."
    assert view["quote"] in view["text"] and "attachment" not in view["text"]
    assert view["scope"] == ("partial" if partial else "full")
    assert view["effect_ids"] == ([] if partial else ["p1"])
    assert view["delivery_id"] in view["text"]


@pytest.mark.parametrize("change", ["quote", "vote", "source", "intent", "version", "hash", "diagnostic", "unbound"])
def test_tampering(change):
    reply, trace, cards, question = example()
    if change == "quote":
        trace["decision"]["selections"][0]["body_quote"] = "Archive the attachment."
    elif change == "vote":
        trace["readings"]["verifier"]["selections"][0]["body_quote"] = "Archive the attachment."
    elif change == "source":
        cards["label"]["body"] += " Extra."
    elif change == "intent":
        question += " Wrong task."
    elif change == "version":
        cards["label"]["version"] += 1
    elif change == "hash":
        reply["response_sha256"] = "unknown"
    elif change == "diagnostic":
        reply["materials"][0]["diagnostic_only"] = True
        del reply["response_sha256"]
        reply["response_sha256"] = digest(reply)
    else:
        trace["query_id"] = "different"
    with pytest.raises(ValueError):
        project_delivery(reply, trace, cards, question=question)


def test_non_delivery():
    assert project_delivery({"status": "needs_clarification"}, {}, {}) == []
    reply, trace, cards, question = example()
    reply["materials"][0]["role"] = "dependency"
    del reply["response_sha256"]
    reply["response_sha256"] = digest(reply)
    assert not project_delivery(reply, trace, cards, question=question)


def test_fresh_worker_can_nominate_a_step_without_receiving_memory():
    p = dict(step=3, operation="app.mark", prerequisite="Read record", action="Marked item", observed_effect="Nonempty result", limits="No later check")
    assert "new_experience" in external_worker_prompt("task", learning=True)
    assert "new_experience" not in external_worker_prompt("task", learning=False)
    assert grounded_worker_step(p, [(3, "app.mark")], learning=True) == p
    assert grounded_worker_step(p, [(3, "app.mark")], learning=False) is None
    assert grounded_worker_step(p, [(4, "app.mark")], learning=True) is None
    assert grounded_worker_step(p, [(3, "app.read")], learning=True) is None
    assert grounded_worker_step({**p, "action": "user@example.com"}, [(3, "app.mark")], learning=True) is None
