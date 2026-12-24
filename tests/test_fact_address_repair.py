"""Bounded repair of pre-publication addresses must preserve the observation."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from era.core import fact_binding, fact_vocabulary as vocabulary, worker_report
from era.experience import memory_typing as typing
from tests.test_citation_contracts import _item


def _case():
    text = "The circulation of Delta's May issue was 17."
    item = dict(_item(), result=text, evidence=text)
    (body,) = worker_report.proposals(dict(context_id="ctx", items=[item]), "ctx", text)
    metadata = dict(
        schema="beacon-v1",
        address=dict(goal="identify circulation", relation="journal issue to circulation", constraints=["print only"]),
        pre=[dict(fact="permission", op="eq", value=True)],
        post=[dict(id="copies", fact="circulation", op="eq", value=17)],
        dependencies=[dict(artifact_id="series", version=3)],
    )
    first = dict(
        kind="знание",
        title="Record",
        preconditions="Print access",
        pre=[],
        subnet="news",
        topic="press",
        beacon=metadata,
        claim=dict(subject="Delta", value="17", period="May", polarity="positive"),
    )
    return body, first


_PAIR = dict(goal="identify circulation", relation="journal edition to circulation")


def _run(monkeypatch, first, second, *, proof=True, settled=True, limit=3):
    body, _ = _case()
    calls = []
    logs = []
    db = SimpleNamespace(subnet_labels=lambda k: [], active_artifacts=lambda: [])
    monkeypatch.setattr(typing.db, "memory_rows", lambda: db)
    monkeypatch.setattr(typing.db, "log", lambda *args: logs.append(args))
    monkeypatch.setattr(typing, "_typify_runtime_context", lambda env: ([], {}))

    def evidence(scope, start):
        assert len(scope.budget.attempts) - start == 1
        if not (proof if start == 0 else settled):
            return None
        return dict(id=scope.budget.attempts[start], model="same-role-model")

    def ask(role, tier, system, user, **kwargs):
        scope = typing.llm.current_scope()
        assert role == "fa" and kwargs["repair_json"] is False
        fmt = kwargs["response_format"]["json_schema"]
        assert fmt["strict"]
        calls.append(fmt["name"])
        scope.budget.calls += 1
        scope.budget.attempts.append("call-" + str(len(calls)))
        if len(calls) == 1:
            assert "record versions" in system
            return deepcopy(first)
        assert kwargs["model"] == "same-role-model" and scope.max_calls == 2
        assert set(fmt["schema"]["properties"]) == {"goal", "relation"}
        payload = json.loads(user)
        assert payload["binding"] == first["claim"]
        assert payload["error"] == dict(reason="reserved_label", forbidden_words=["issue"])
        return deepcopy(second)

    monkeypatch.setattr(typing, "_known_typify_response", evidence)
    monkeypatch.setattr(typing.llm, "ask_role_json", ask)
    with typing.llm.call_scope(max_calls=limit):
        result = typing.typify(body, "docs", "shelf", strict_beacon=True)
    assert calls == ["era_fact_typing_v1", "era_fact_address_repair_v1"][: len(calls)]
    assert result["body"] == body
    return result, calls, logs


def test_repair_only_changes_the_label_pair_and_still_binds_original_text(monkeypatch):
    body, first = _case()
    result, calls, logs = _run(monkeypatch, first, _PAIR)
    assert len(calls) == 2 and logs[-1][2]["accepted"]
    meta = result["beacon"]
    claim = fact_binding.bound(result, meta)
    assert claim["relation"] == _PAIR["relation"]
    assert claim["statement"] == fact_binding.parts(body)[0]
    assert all(claim[k] == v for k, v in first["claim"].items())
    assert meta["address"]["constraints"] == ["print only"]
    assert meta["pre"][0]["fact"] == "permission" and meta["pre"][0]["value"] is True
    assert meta["post"] == first["beacon"]["post"]
    assert meta["dependencies"] == first["beacon"]["dependencies"]


@pytest.mark.parametrize(
    "reply",
    [
        {},
        dict(goal="", relation=""),
        dict(_PAIR, constraints=[]),
        dict(_PAIR, relation="journal issue to circulation"),
        dict(_PAIR, goal="identify currency"),
        dict(_PAIR, relation="edition to circulation"),
        dict(_PAIR, relation="printer edition to circulation"),
        dict(goal="identify mass kg", relation="journal edition to mass kg"),
    ],
)
def test_bad_answer_does_not_get_another_try_or_an_admissible_address(monkeypatch, reply):
    _, first = _case()
    result, calls, logs = _run(monkeypatch, first, reply)
    assert len(calls) == 2 and not logs[-1][2]["accepted"]
    claim = result["beacon"]["claim"]
    assert not vocabulary.directed_fact(claim["goal"], claim["relation"])


@pytest.mark.parametrize("mode", ["valid", "unbound", "contradictory", "negative", "no_proof", "no_budget"])
def test_no_extra_work_on_ineligible_claim(monkeypatch, mode):
    _, first = _case()
    if mode == "valid":
        first["beacon"]["address"].update(_PAIR)
    elif mode == "unbound":
        first["claim"]["value"] = "33"
    elif mode == "contradictory":
        first["beacon"]["address"]["goal"] = "identify revenue"
    elif mode == "negative":
        first["beacon"]["address"]["relation"] = "journal without permission to circulation"
    result, calls, _ = _run(monkeypatch, first, _PAIR, proof=mode != "no_proof", limit=1 if mode == "no_budget" else 3)
    assert len(calls) == 1
    assert ("claim" in result["beacon"]) == (mode != "unbound")


def test_unknown_execution_does_not_advance_typing(monkeypatch):
    _, first = _case()
    with pytest.raises(typing.llm.LLMBudgetError):
        _run(monkeypatch, first, _PAIR, settled=False)


def test_diagnostics_leave_dictionary_and_canonicalization_unchanged():
    assert vocabulary.address_error("identify birth date", "person to date of birth") is None
    assert vocabulary.address_error("identify area", "country to area km")["reason"] == "goal_target_mismatch"
    assert vocabulary.address_error("find venue", "team")["reason"] == "relation_separator"
    for word in vocabulary._UNSAFE:
        pair = ("identify output", f"branch {word} to output")
        assert vocabulary.address_error(*pair)["forbidden_words"] == [word]
        assert vocabulary.canonical_pair(*pair) == pair
        assert not vocabulary.directed_fact(*pair)
