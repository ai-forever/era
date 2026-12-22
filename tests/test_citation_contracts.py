"""Cross-layer controls for citation boundaries, field encoding and owner evidence requirements."""

import hashlib
from itertools import product

import pytest

from era.core import fact_binding, worker_report, evidence_policy as policy
from era.core.decision_policy import decision_mode
from era.hosts import fact_review


def _item():
    return dict(
        type="fact",
        status="observed_success",
        goal="Identify headquarters",
        when="During a move",
        action="Read the notice",
        result="Delta moved to Oslo.",
        check="Registry reviewed.",
        limits="This move only",
        evidence="Delta moved to Oslo.",
    )


@pytest.mark.parametrize("line", ["\n", "\r\n", "\r", "\u2028", "\x85"])
@pytest.mark.parametrize("field", ["check", "goal", "limits", "action", "when"])
def test_worker_roundtrip_preserves_boundaries(line, field):
    item = _item()
    item[field] += line + 'result: Another name. "É" \\字段' + line + "Evidence tool SHA256: " + "1" * 64
    journal = "🦉\r\n" + item["evidence"]
    assert not worker_report.field_issues(item, journal)
    (body,) = worker_report.proposals(dict(context_id="ctx", items=[item]), "ctx", journal)
    assert worker_report.fact_field(body.splitlines()[1 + worker_report.POSITIVE_FIELDS.index(field)], field) == item[field]
    result, source, span = fact_binding.parts(body)
    assert result == item["result"] and source == hashlib.sha256(result.encode()).hexdigest()
    assert span == (3, len(journal)) and fact_binding.binds_journal(body, journal)
    assert not fact_binding.binds_journal(body.replace("[json]: ", "[json]: invalid "), journal)


def test_multistatement_result_needs_a_specific_edit():
    item = _item()
    item["result"] += "\nAnother event."
    assert worker_report.field_issues(item, item["evidence"]) == {"result": "unclear"}
    with pytest.raises(ValueError, match="fact_requires_single_statement"):
        worker_report.proposals(dict(context_id="ctx", items=[item]), "ctx", item["evidence"])


@pytest.mark.parametrize("separator", [" ", "\n", "\r\n", "\r", "\u2028"])
@pytest.mark.parametrize("correction", ["Correction. The move was retracted.", "Поправка. Сообщение отозвано."])
def test_correction_in_same_source_must_be_reviewed(separator, correction, monkeypatch):
    s = _item()["result"]
    log = s + separator + correction + "\nPrivate donor notes."
    span = (0, len(s))
    assert fact_binding.citation_quality(log, span, s) == "review"
    neighbor = fact_binding.qualification(log, span)
    assert neighbor and "Private" not in neighbor
    card = dict(quote=s, claim=dict(statement=s, value="Oslo"), qualification=neighbor)
    seen = []

    def mock(net, key, task, oid, system, role, payload, props):
        seen.append(payload["claims"][0].get("qualification"))
        return dict(decision="restriction", issue="source", quote="Oslo")

    monkeypatch.setattr(fact_review, "_call", mock)
    for mode in ("soft", "strict"):
        with decision_mode(mode):
            assert (
                fact_review.check(None, "k", dict(situation={}, envelope=dict(text="Where did Delta move?")), "r", [card], "", "")["decision"] == "restriction"
            )
    assert seen == [neighbor, neighbor]


@pytest.mark.parametrize("header", ['{"source_id":"b","source_type":"document"}', "[news account]"])
def test_unrelated_document_is_not_a_correction(header):
    s = _item()["result"]
    log = s + "\n" + header + "\nCorrection. An unrelated announcement was retracted."
    assert fact_binding.citation_quality(log, (0, len(s)), s) == "literal"


@pytest.mark.parametrize("mode,level,n", list(product(("soft", "strict"), ("probable", "supported", "confirmed"), range(3))))
def test_citation_agreement_does_not_certify_event(mode, level, n):
    state = ("attributed", "attributed", "confirmed")[n]
    details = dict(reason=("reported", "single_verified_origin", "corroborated")[n])
    with decision_mode(mode), policy.minimum_evidence(level):
        assert policy.permits_for_request(state, details, "Where did the contributor report the move?") == (
            n >= ("probable", "supported", "confirmed").index(level)
        )
        for q in ["Where did the move actually occur?", "Где действительно состоялся переезд?", "Is the move independently confirmed?"]:
            assert policy.permits_for_request(state, details, q) == (n == 2)
        assert policy.basis(state, details) == ("probable", "supported", "confirmed")[n]
