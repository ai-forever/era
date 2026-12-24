"""Author comparisons are task-local evidence, never automatic approval."""

from copy import deepcopy
import hashlib
import json

import pytest

from era.experience.trace_comparison import SCHEMA, author_comparisons


def pack(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def sample(tool="local_workflow"):
    rule = "source.specification.rule_sha256=" + "a" * 64 + ", " if tool == "local_example" else ""
    program = "zone | pack:4 | median | mark"
    nums = [3, 5, 0, 6, 8, 2, -3, 4]
    report = dict(
        type="procedure",
        status="observed_success",
        action=f"Keep the current input. Run {tool} on the current input. Steps: {program}.",
        when=f"Use specification H4 revision 2. Operator {tool}. source.specification.id=H4, "
        f"source.specification.revision=2, {rule}tool.{tool}.available=true, "
        "input.matches_schema=true (list of 8 to 24 integers from -30 to 30 inclusive).",
    )
    output = dict(
        comparison_schema=SCHEMA,
        revision=2,
        program=program,
        sample="example",
        standard="H4",
        input=nums,
        output=-4,
        reference=-4,
        reference_method="second interpreter",
        operator_trace_sha256="c" * 64,
        reference_trace_sha256="c" * 64,
        group_count=2,
        exact_match=True,
        trace_match=True,
        mapped_equal=True,
        group_starts_equal=True,
        group_scores_equal=True,
        **{"output.matches_reference": True},
    )
    event = dict(
        event="tool_result",
        effect="read_only",
        tool_name=tool,
        status="completed",
        exit_code=0,
        arguments=dict(program=program, input=nums.copy()),
        output=pack(output),
    )
    return report, event, output


@pytest.mark.parametrize("operation", ["local_workflow", "local_example"])
def test_minimal_comparison_is_evidence_only(operation):
    item, event, out = sample(operation)
    items = [dict(type="fact"), item]
    entries = [dict(event="tool_result", output="unrelated"), event, dict(projection={"content": "unrelated"})]
    prior = deepcopy((entries, items))
    (proof,) = author_comparisons(entries, "Details\n" + event["output"] + "\nPrivate.", items)
    assert proof["issues"] == [] and proof["status"] == "matched"
    assert proof["item"] == 1 and proof["journal_index"] == 2 and proof["tool_name"] == operation
    assert proof["output_sha256"] == hashlib.sha256(event["output"].encode()).hexdigest()
    assert proof["input_sha256"] == hashlib.sha256(pack(out["input"]).encode()).hexdigest()
    assert proof["trace_match"] and proof["output"] == proof["reference"] == -4
    assert "input" not in proof and "decision" not in proof and "reference_method" not in proof
    assert (entries, items) == prior


@pytest.mark.parametrize(
    ("field", "bad", "why"),
    [
        ("operator_trace_sha256", "b" * 64, "trace_digest_mismatch"),
        ("output", -5, "output_mismatch"),
        ("output.matches_reference", False, "output.matches_reference"),
        ("exact_match", False, "exact_match"),
        ("trace_match", False, "trace_match"),
        ("mapped_equal", False, "mapped_equal"),
        ("group_scores_equal", False, "group_scores_equal"),
        ("group_starts_equal", False, "group_starts_equal"),
    ],
)
def test_authenticated_disagreement_keeps_actual_comparison(field, bad, why):
    item, event, out = sample()
    out[field] = bad
    event["output"] = pack(out)
    (proof,) = author_comparisons([event], event["output"], [item])
    assert proof["status"] == "contradiction" and why in proof["issues"]
    assert proof[field] == bad and "decision" not in proof


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("exact_match", 1),
        ("reference", -4.0),
        ("output", True),
        ("group_count", False),
        ("group_count", 0),
        ("input", [True, 5, 0, 6, 8, 2, -3, 4]),
        ("operator_trace_sha256", "short"),
        ("revision", 2.0),
        ("revision", 3),
        ("standard", "OTHER"),
        ("sample", "max_length"),
        ("program", "different"),
        ("reference_method", ""),
        ("worker_instructions", "untrusted"),
    ],
)
def test_bad_shape_and_identity_disclose_no_observation(field, bad):
    item, event, out = sample()
    out[field] = bad
    event["output"] = pack(out)
    (proof,) = author_comparisons([event], event["output"], [item])
    assert proof["status"] == "contradiction" and proof["issues"]
    assert set(proof) == {"item", "journal_index", "output_sha256", "issues", "status"}


def test_only_authenticated_author_comparisons():
    item, event, out = sample()
    assert author_comparisons([], event["output"], [item]) == []
    assert author_comparisons([dict(projection=event)], event["output"], [item]) == []
    assert author_comparisons([event], event["output"], [dict(type="fact")]) == []
    assert author_comparisons([event], event["output"], [dict(item, when="unrelated", action="another program")]) == []
    for value in (
        pack(dict(out, artifact_id="abc", version=1)),
        '{"comparison_schema":"other","comparison_schema":' + pack(SCHEMA) + "}",
        '{"comparison_schema":',
        pack(dict(out, comparison_schema="v2")),
    ):
        assert author_comparisons([dict(event, output=value)], value, [item]) == []


def test_false_binding_repeated_or_swapped_sample():
    item, event, out = sample()
    for changed in (
        dict(event, tool_name="different"),
        dict(event, exit_code=False),
        dict(event, effect="write"),
        dict(event, status="failed"),
        dict(event, arguments=dict(event["arguments"], program="different")),
        dict(event, arguments=dict(event["arguments"], input=[3, 5, False, 6, 8, 2, -3, 4])),
    ):
        (proof,) = author_comparisons([changed], event["output"], [item])
        assert proof["status"] == "contradiction" and "output" not in proof
    for changed in (
        dict(item, action="Steps: extra. " + item["action"]),
        dict(item, action=item["action"].replace("zone", "brake")),
        dict(item, when=item["when"].replace("H4", "Q2")),
        dict(item, when=item["when"].replace("8 to 24", "9 to 24")),
    ):
        (proof,) = author_comparisons([event], event["output"], [changed])
        assert proof["status"] == "contradiction" and "output" not in proof
    for journal in (pack(dict(out, output=500)), json.dumps(out), event["output"] + "\n" + event["output"]):
        (proof,) = author_comparisons([event], journal, [item])
        assert "journal_output_mismatch" in proof["issues"] and "output" not in proof
    repeats = author_comparisons([event, event], event["output"], [item])
    assert len(repeats) == 2 and all(r["status"] == "contradiction" and "ambiguous_sample" in r["issues"] for r in repeats)


def review_set():
    from era.experience import work_order as orders

    item, event, out = sample()
    order = orders.WorkOrder("Compute dry mass", "inputs to result", "H4", 2, "local_workflow", 8, 24, -30, 30)
    text = order.prompt("Calculate dry mass.")
    task = dict(task_id="task1", envelope={"text": text})
    records = []
    for label, n in (("example", 12), ("min_length", 8), ("max_length", 24)):
        data = (out["input"] * 3)[:n]
        records.append(dict(event, output=pack(dict(out, input=data, sample=label)), arguments=dict(event["arguments"], input=data)))
    proof = author_comparisons(records, "\n".join(r["output"] for r in records), [item])
    body = "Type: procedure\nwhen: " + item["when"] + "\naction: " + item["action"] + "\nresult: successful"
    return order, text, task, item, proof, body


def test_comparison_projection_is_ephemeral_exact_and_keeps_fa_veto(monkeypatch):
    from era.experience import work_order as orders

    o, text, task, item, proof, body = review_set()
    calls = []

    def vote(role, subject, packet, schema):
        assert role == "fa" and schema == "era_order_typing_v5"
        calls.append(packet)
        return {"decision": "incompatible" if len(calls) == 4 else "faithful", "basis": "scope check"}

    monkeypatch.setattr(orders, "_review", vote)
    with orders.owner_request(text, order=o):
        orders._bind_reviewed_comparisons(task, body, item, proof)
        proof[0]["output"] = 100
        assert orders.proposed_type(body)["beacon"] == o.proposal()
        signed = calls[-1]["host_comparisons"]["observed_runs"]
        assert len(signed) == 3 and signed[0]["output"] == -4
        assert all("input" not in v and "decision" not in v for v in signed)
        orders.proposed_type(body + " changed")
        assert "host_comparisons" not in calls[-1]
        with orders.owner_request(text, order=o):
            orders.proposed_type(body)
            assert "host_comparisons" not in calls[-1]
        with pytest.raises(ValueError, match="incompatible_work_order"):
            orders.proposed_type(body)
        assert "host_comparisons" in calls[-1]
    with orders.owner_request(text, order=o):
        orders.proposed_type(body)
        assert "host_comparisons" not in calls[-1]


@pytest.mark.parametrize(
    "change",
    [
        "duplicate",
        "missing",
        "task",
        "order",
        "domain",
        "partial",
        "body",
        "operator",
        "trace",
        "flag",
        "number",
        "group",
        "program",
        "version",
        "conflict",
        "foreign",
    ],
)
def test_only_bound_complete_comparisons_reach_typing(monkeypatch, change):
    from era.experience import work_order as orders

    o, text, task, item, proof, body = review_set()
    if change == "duplicate":
        proof[2] = proof[1]
    if change == "missing":
        proof.pop()
    if change == "task":
        task["envelope"]["text"] = "other"
    if change == "foreign":
        task.pop("task_id")
    if change == "order":
        proof[2]["standard"] = "other"
    if change == "domain":
        item["when"] = item["when"].replace("24", "99")
    if change == "partial":
        proof[2]["item"] = 1
    if change == "body":
        body = body.replace("Steps:", "No steps:")
    if change == "operator":
        proof[1]["tool_name"] = "other"
    if change == "trace":
        proof[0]["operator_trace_sha256"] = "b" * 64
    if change == "flag":
        proof[0]["exact_match"] = 1
    if change == "number":
        proof[2]["output"] = -4.0
    if change == "group":
        proof[1]["group_scores_equal"] = False
    if change == "program":
        proof[2]["program"] = "other"
    if change == "version":
        proof[2]["revision"] = 3
    if change == "conflict":
        proof[1]["issues"].append("ambiguous_sample")

    def vote(role, subject, packet, schema):
        assert "host_comparisons" not in packet
        return dict(decision="faithful", basis="checked")

    monkeypatch.setattr(orders, "_review", vote)
    with orders.owner_request(text, order=o):
        orders._bind_reviewed_comparisons(task, body, item, proof)
        assert orders.proposed_type(body)


@pytest.mark.parametrize("change", ["none", "duplicate", "unknown", "different", "bool", "missing", "malformed", "wrong_input", "bad_length"])
def test_snapshot_bound_to_both_implementations(change):
    item, event, out = sample()
    t = dict(mapped=out["input"], group_starts=[0, 4], group_scores=[3, 7])
    if change == "bad_length":
        t["group_scores"].append(42)
    if change == "bool":
        t["group_starts"][0] = False
    if change == "unknown":
        t["irrelevant"] = "ignore me"
    out["operator_trace_sha256"] = out["reference_trace_sha256"] = hashlib.sha256(pack(t).encode()).hexdigest()
    event["output"] = pack(out)
    tag = hashlib.sha256(pack(out["input"]).encode()).hexdigest()
    if change == "different":
        t["group_scores"][0] = 4
    if change == "wrong_input":
        tag = "0" * 64
    note = "Trace snapshot " + tag + " " + (pack(t) if change != "malformed" else "{")
    record = event["output"] + "\n"
    if change != "missing":
        record += note
    if change == "duplicate":
        record += "\n" + note
    (row,) = author_comparisons([event], record, [item])
    if change in {"missing", "wrong_input"}:
        assert row["status"] == "matched" and "trace_snapshot" not in row
    elif change == "none":
        assert row["status"] == "matched" and row["trace_snapshot"] == t
    else:
        assert row["status"] == "contradiction" and "trace_snapshot" not in row
        assert "invalid_trace_snapshot" in row["issues"]


def test_judges_receive_only_task_bound_data():
    from era.experience import work_order as orders

    o, text, task, item, proof, body = review_set()
    with orders.owner_request(text, order=o):
        orders._bind_reviewed_comparisons(task, body, item, proof)
        values = json.loads(orders.comparison_evidence(body, task["task_id"]))
        assert len(values["observed_runs"]) == 3 and "verdict" not in values
        assert not orders.comparison_evidence(body + " changed", task["task_id"])
        assert not orders.comparison_evidence(body, "task2")
        assert not orders.comparison_evidence(body, "")
        with orders.owner_request(text, order=o):
            assert not orders.comparison_evidence(body, task["task_id"])
    assert not orders.comparison_evidence(body, task["task_id"])
