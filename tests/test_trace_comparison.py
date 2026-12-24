import json
import pytest
from era.experience import trace_comparison as check, practice_verify as verifier, work_order as orders


def packet():
    card = dict(id="card-x", version=3, content_sha256="b" * 64)
    args = dict(artifact_id=card["id"], version=3, content_sha256=card["content_sha256"], input=[2, 1], program="sum")
    out = dict(
        **args,
        comparison_schema=check.SCHEMA,
        output=3,
        reference=3,
        group_count=1,
        operator_trace_sha256="c" * 64,
        reference_trace_sha256="c" * 64,
        reference_method="second evaluator",
        exact_match=True,
        trace_match=True,
        group_starts_equal=True,
        group_scores_equal=True,
        mapped_equal=True,
    )
    out["output.matches_reference"] = True
    ev = dict(event="tool_result", status="completed", exit_code=0, arguments=args, output=json.dumps(out))
    return dict(
        execution_evidence=dict(provenance="authenticated_session_adapter", journal_entries={"1": ev}),
        applications=[dict(delivered=card, claimed_local_result="success", cited_journal_indexes=[1])],
    )


@pytest.mark.parametrize(
    "k,v",
    [
        ("artifact_id", "other"),
        ("reference", 7),
        ("version", 2),
        ("group_count", False),
        ("mapped_equal", False),
        ("group_scores_equal", 1),
        ("input", [2, True]),
        ("program", "else"),
        ("reference_trace_sha256", "d" * 64),
        ("trace_match", False),
        ("output.matches_reference", None),
    ],
)
def test_bad_event(k, v):
    p = packet()
    assert not check.contradictions(p)
    ev = p["execution_evidence"]["journal_entries"]["1"]
    ev["output"] = json.dumps({**json.loads(ev["output"]), k: v})
    assert check.contradictions(p) == {"card-x"}
    p["applications"][0]["claimed_local_result"] = "failure"
    assert not check.contradictions(p)


def test_current_request_not_published():
    o = orders.WorkOrder("Weight measurement", "inputs to result", "a-1", 2, "scale", 2, 4, 1, 8)
    text = o.prompt("Input: [2,6].")
    assert orders._invocation(o, text)["immutable_request_details"] == "Input: [2,6]."
    assert orders._invocation(o, text)["required_operator"] == "scale"
    assert "[2,6]" not in json.dumps(o.proposal())
    with pytest.raises(ValueError):
        orders._invocation(o, text.replace("revision 2", "revision 1"))


@pytest.mark.parametrize("negative,broken", [(False, False), (False, True), (True, False), (True, True)])
def test_receipt_does_not_override_verifier(monkeypatch, negative, broken):
    p = packet()
    if broken:
        event = p["execution_evidence"]["journal_entries"]["1"]
        event["arguments"]["input"] = [3]
    calls = []

    def answer(role, *a, **k):
        calls.append(role)
        return dict(
            assessments=[
                dict(
                    artifact_id="card-x",
                    verdict="rejected" if negative else "verified",
                    applicability_confirmed=True,
                    use_confirmed=True,
                    causal_material_fault=False,
                    reason="checked",
                )
            ]
        )

    monkeypatch.setattr(verifier.llm, "ask_role_json", answer)
    monkeypatch.setattr(verifier.config, "role_models", lambda: __import__("types").SimpleNamespace(verifier="local-test"))
    result = verifier._assess_packet(p, {"card-x"})
    assert calls == ["verifier"]
    assert result["card-x"]["verdict"] == ("rejected" if negative or broken else "verified")


def test_owner_comparison_is_evidence_only_and_discrepancies_cannot_be_ignored():
    from era.experience.experience_intake import _bind_comparisons

    items = [dict(type="procedure"), dict(type="fact")]
    issues = [{}, {}]
    data = {}
    proof = dict(item=0, status="matched")
    _bind_comparisons(data, items, issues, [proof])
    assert issues == [{}, {}] and data == {"host_comparisons": [proof]}
    for index in (-1, 3, True, 1):
        with pytest.raises(ValueError):
            _bind_comparisons(data, items, issues, [dict(proof, item=index)])
    _bind_comparisons(data, items, issues, [dict(proof, status="contradiction")])
    assert issues == [{"check": "inconsistent"}, {}]
    _bind_comparisons(data, items, issues, [proof])
    assert issues[0] == {"check": "inconsistent"}
