"""Independent contract, source, lifecycle, disagreement and non-delivery controls."""

from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import json
from unittest.mock import patch, Mock

import pytest

from era.core.entity_facts import project, build_entity_request
from era.core.situation_fragments import TaskFragments
from .compat_v2.task_facts import build_request
from era.experience.entity_preview import evaluate_cards
from era.foundation.task_fact_protocol import ENTITY_FACT_SCHEMA
from era.hosts.autonomy_backend import CoreBackend
from era.hosts.batch_preview import _interpret


def _graph(status="active"):
    text = f"Batch 0042 is {status}. Invoice 75."
    f = TaskFragments(text, "isolated")
    first, second = [x["fragment_id"] for x in f.items]
    entities = [
        dict(id="lot", type="batch", fragment_id=first, span=[0, 5]),
        dict(id="bill", type="invoice", fragment_id=second, span=[text.index("Invoice"), text.index("Invoice") + 7]),
    ]
    claims = []
    for field, value, binding, fragment in [
        ("batch.serial", "0042", "lot", first),
        ("batch.status", status, "lot", first),
        ("invoice.number", "75", "bill", second),
    ]:
        start = text.index(value)
        claims.append(
            dict(
                id=field,
                field=field,
                entity=binding,
                value=value,
                span=[start, start + len(value)],
                fragment_id=fragment,
                mode="asserted",
                time="current",
                evidence=None,
                replaces=[],
            )
        )
    return f, dict(schema=ENTITY_FACT_SCHEMA, target="lot", coverage=[first, second], entities=entities, claims=claims)


def _card(name, serial="0042", op="eq"):
    return {"id": name, "version": 3, "action": name, "pre": [{"fact": "batch.serial", "op": op, "value": serial}]}


def _decide(f, graph, *cards, host=None, require_host=True):
    return [x["state"] for x in evaluate_cards(project(f, graph), list(cards), context={}, host=host or {}, require_host=require_host)]


def test_v2_hides_answers_from_the_reader():
    f, _ = _graph()
    one = [dict(fact="batch.serial", value="hidden", op="eq")]
    another = dict(fact="invoice.number", op="eq", value=73)
    system, user = build_request(f, [*one, another])
    assert (system, user) == build_request(f, [another, {**one[0], "op": "ne", "value": "opposite"}, *one])
    assert "hidden" not in user and set(json.loads(user)) == {"fields", "fragments"}
    assert "opposite" not in build_entity_request(f)[1]


@pytest.mark.parametrize(
    "defect", ["id", "text", "bounds", "partial", "owner", "cycle", "missing", "extra", "scope", "reference", "mode", "duplicate", "coverage", "float"]
)
def test_invalid_graph_is_rejected_as_a_whole(defect):
    f, g = _graph()
    c = g["claims"][0]
    if defect == "id":
        c["fragment_id"] = "unknown"
    if defect == "text":
        c["value"] = "42"
    if defect == "bounds":
        c["span"] = [6, 500]
    if defect == "partial":
        c.update(value="42", span=[8, 10])
    if defect == "owner":
        c["entity"] = "bill"
    if defect == "cycle":
        c["replaces"] = [c["id"]]
    if defect == "missing":
        del c["time"]
    if defect == "extra":
        g["score"] = 100
    if defect == "scope":
        f = TaskFragments(f.task_text, "different")
    if defect == "reference":
        c["evidence"] = dict(fragment_id=g["coverage"][1], span=c["span"])
    if defect == "mode":
        c["mode"] = "confirmed"
    if defect == "duplicate":
        g["claims"].append(deepcopy(c))
    if defect == "coverage":
        g["coverage"].pop()
    if defect == "float":
        c["span"][0] = 6.0
    with pytest.raises(ValueError):
        project(f, g)


def test_separate_objects_never_join_and_ambiguous_ne_is_unknown():
    f, g = _graph()
    assert _decide(f, g, _card("ship"), _card("ship", "75"), require_host=False) == ["true", "false"]
    g["entities"][1].update(type="batch")
    g["claims"][2].update(field="batch.serial")
    g["claims"][1].update(entity="bill")
    assert _decide(f, g, _card("ship"), require_host=False) == ["unknown"]
    g["target"] = None
    assert _decide(f, g, _card("lookup", "2", "ne"), _card("lookup", True, "exists")) == ["unknown", "unknown"]


@pytest.mark.parametrize("status,allowed,other", [("active", "ship", "handle_cancellation"), ("cancelled", "handle_cancellation", "ship")])
def test_action_confirmation_is_bound_to_the_same_batch(status, allowed, other):
    f, g = _graph(status)
    a, b = _card(allowed), _card(other)
    name = "shipment.approved_serial" if allowed == "ship" else "cancellation.approved_serial"
    assert _decide(f, g, a, b) == ["unknown", "false"]
    assert _decide(f, g, a, b, host={name: "0042"}) == ["true", "false"]
    assert _decide(f, g, a, b, host={name: "42"}) == ["false", "false"]
    assert _decide(f, g, a, b, host={}) == ["unknown", "false"]
    g["claims"].pop(1)
    assert _decide(f, g, a, host={name: "0042"}) == ["unknown"]


@pytest.mark.parametrize("status,mode,lookup", [("cancelled", "negated", "true"), ("active", "negated", "unknown"), ("cancelled", "revoked", "unknown")])
def test_exclusion_is_not_positive_evidence(status, mode, lookup):
    f, g = _graph(status)
    g["claims"][1].update(mode=mode)
    host = {"shipment.approved_serial": "0042", "cancellation.approved_serial": "0042"}
    explicit = _card("lookup")
    explicit["pre"].append({"fact": "batch.status", "op": "eq", "value": "active"})
    assert _decide(f, g, _card("lookup"), _card("ship"), _card("handle_cancellation"), explicit, host=host) == [lookup, "unknown", "unknown", "unknown"]
    if mode == "negated":
        opposite = "active" if status == "cancelled" else "cancelled"
        g["claims"].append(dict(g["claims"][1], id="other", value=opposite))
        assert _decide(f, g, _card("lookup")) == ["unknown"]


def test_old_contract_does_not_authorize_an_action():
    f, g = _graph()
    assert _decide(f, g, _card(None), _card("lookup"), _card("ship"), _card("lookup", 42)) == ["unknown", "true", "unknown", "false"]
    g["claims"][0].update(mode="revoked")
    assert _decide(f, g, _card("lookup"), _card("ship"), require_host=False) == ["unknown", "unknown"]


def test_host_policy_prevents_a_model_request_for_only_batch():
    session = {"session_id": "session", "namespace": "test", "project_id": "test", "client": "owner"}
    with (
        patch("era.experience.task_facts.blocked_conditions", return_value=[_card("lookup")["pre"][0]]),
        patch("era.experience.task_facts.ground_task_facts") as ask,
    ):
        result = CoreBackend().ground_task_facts(session, {"batch_fact_policy": "host"}, {})
        assert result["facts"] == [] and result["unconfirmed_roles"]
        ask.assert_not_called()


def test_stored_interpretation_is_immutable_and_replay_is_free(tmp_path):
    backend = Mock()
    backend.owner.models = {"fa": "reader"}
    backend._model_scope = Mock(return_value=nullcontext(Mock(records=[{}])))
    f, g = _graph()
    with patch("era.hosts.batch_preview.llm.ask_role_json", return_value=g) as request:
        a, reused = _interpret(backend, tmp_path, "task", f)
        assert not reused
        assert _interpret(backend, tmp_path, "task", f) == (a, True)
        path = next(tmp_path.glob("*.json"))
        changed = json.loads(path.read_text("utf8"))
        changed["result"]["response"]["target"] = None
        path.write_text(json.dumps(changed), "utf8")
        with pytest.raises(ValueError, match="invalid_preview_record"):
            _interpret(backend, tmp_path, "task", f)
        assert request.call_count == 1


def test_interrupted_request_does_not_resend(tmp_path):
    backend = Mock()
    backend.owner.models = {"fa": "reader"}
    backend._model_scope.return_value = nullcontext(Mock(records=[]))
    f, _ = _graph()
    with patch("era.hosts.batch_preview.llm.ask_role_json", side_effect=TimeoutError) as request:
        with pytest.raises(TimeoutError):
            _interpret(backend, tmp_path, "task", f)
        with pytest.raises(RuntimeError, match="unresolved_preview"):
            _interpret(backend, tmp_path, "task", f)
        assert request.call_count == 1
