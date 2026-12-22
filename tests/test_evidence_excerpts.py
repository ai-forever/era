"""An evidence excerpt can be copied from a tool result, with its quotes and line breaks."""

from __future__ import annotations

import pytest

from era.experience.practice_core import InvalidApplicationReport
from era.experience.practice_evidence import _check_evidence_refs, _EvidenceSources, entry_texts, resolve_evidence
from era.experience.verifier import application_journal

OUTPUT = 'TRY 1\n{"status": "CONFIRMED", "confirmation": "A-D701B55F"}\nRESULT: ok'
JOURNAL = [
    {"event": "tool_result", "tool_name": "python", "output": "{'docs': 'Stand A'}", "arguments": {"code": "print(1)"}},
    {"event": "tool_result", "tool_name": "python", "output": OUTPUT, "arguments": {"code": "import hmac\nprint(hmac.new(b'k', b'm').hexdigest())"}},
    {"projection": {"fact": "order amount", "value": "1250.50"}},
]


def report(*excerpts: str, ref: str = "journal") -> dict:
    return {"evidence": [{"ref": ref, "excerpt": e} for e in excerpts], "pre_observations": [], "post_observations": []}


class TestFind:
    @pytest.mark.parametrize(
        "excerpt",
        [
            '"status": "CONFIRMED"',  # double quotes, escaped in the canonical form
            "TRY 1\n{",  # a line break
            "A-D701B55F",  # no special characters at all
            "import hmac\nprint(hmac.new",  # a multi-line code excerpt
        ],
    )
    def test_decoded_text_of_a_tool_result_is_found(self, excerpt) -> None:
        assert _EvidenceSources(JOURNAL).find("journal", excerpt)[0] is not None

    def test_the_text_of_one_entry_with_journal_n(self) -> None:
        sources = _EvidenceSources(JOURNAL)
        assert sources.find("journal:2", '"status": "CONFIRMED"')[0] is not None
        assert sources.find("journal:1", '"status": "CONFIRMED"')[0] is None

    def test_an_excerpt_that_is_not_in_the_capture_is_still_rejected(self) -> None:
        assert _EvidenceSources(JOURNAL).find("journal", '"status": "REJECTED"')[0] is None

    def test_field_names_are_not_evidence(self) -> None:
        # Decoding keeps values only, so a key such as "tool_name" cannot be cited as if the tool had printed it.
        assert _EvidenceSources(JOURNAL).find("journal", "tool_name\npython")[0] is None

    def test_old_canonical_excerpts_still_match(self) -> None:
        assert _EvidenceSources(JOURNAL).find("journal", '"tool_name":"python"')[0] is not None


class TestReports:
    def test_check_accepts_a_quoted_excerpt(self) -> None:
        _check_evidence_refs(report('"status": "CONFIRMED"'), _EvidenceSources(JOURNAL))

    def test_rejection_explains_what_is_accepted(self) -> None:
        with pytest.raises(InvalidApplicationReport) as caught:
            _check_evidence_refs(report("never printed"), _EvidenceSources(JOURNAL))
        assert caught.value.code == "evidence_not_in_capture" and "exactly" in caught.value.detail

    def test_resolution_binds_the_excerpt(self) -> None:
        result = resolve_evidence(report('"confirmation": "A-D701B55F"'), JOURNAL)
        assert result["complete"] and not result["unresolved_refs"]


class TestVerifierJournal:
    def test_cited_entry_is_selected_by_decoded_excerpt(self) -> None:
        import json

        captured = json.dumps(JOURNAL)
        resolution = resolve_evidence(report('"status": "CONFIRMED"'), JOURNAL)
        shown, bindings, omitted = application_journal(captured, {"r1": resolution})
        assert bindings == {"r1": [2]} and not omitted

    def test_entry_texts(self) -> None:
        assert entry_texts("plain") == ["plain"]
        assert entry_texts({"a": "x\ny", "b": [1, "z"]})[-1] == "x\ny\nz"
