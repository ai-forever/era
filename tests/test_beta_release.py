"""Offline release checks, requiring no real publisher, reports or user profiles."""

import hashlib
import zipfile

import pytest

from tools import release_guard as gate


@pytest.mark.parametrize("status", ["skipped", "failure", "error"])
def test_failed_integration_cannot_produce_a_release_proof(tmp_path, status):
    report = tmp_path / "test.xml"
    report.write_text(f'<testsuite><testcase name="test_mixed_receipt_load"/><testcase name="other"><{status}/></testcase></testsuite>')
    with pytest.raises(ValueError, match="incomplete_integration"):
        gate.integration_result(report)


def test_no_release_credit_for_a_deselected_concurrency_test(tmp_path):
    report = tmp_path / "test.xml"
    report.write_text('<testsuite><testcase name="other"/></testsuite>')
    with pytest.raises(ValueError, match="missing_concurrency_test"):
        gate.integration_result(report)
    report.write_text('<testsuites><testsuite><testcase name="test_mixed_receipt_load"/><testcase name="other"/></testsuite></testsuites>')
    assert gate.integration_result(report) == 2


def test_verify_every_file_in_the_kit(tmp_path):
    archive = tmp_path / "example.zip"
    payload = b"example"
    with zipfile.ZipFile(archive, "w") as kit:
        kit.writestr("docs/introduction.md", payload)
    entry = dict(path="docs/introduction.md", size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    with zipfile.ZipFile(archive) as kit:
        gate.verify_entry(kit, entry)
        for override, reason in ((dict(size=0), "member_size"), (dict(sha256="0" * 64), "member_digest"), (dict(path="../readme.md"), "unsafe_entry")):
            with pytest.raises(ValueError, match=reason):
                gate.verify_entry(kit, entry | override)
