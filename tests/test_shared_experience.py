"""Check the SDK example without sending requests to a model provider."""

import os
from unittest.mock import Mock

import pytest

from examples import shared_experience as demo
from tests.test_network_receipt_recovery import profile as profile


def test_import_crosses_empty_page_and_rejects_a_loop():
    assert demo.import_ids(demo.REVIEWS, "X-Page-After") == [21, 22, 23]
    with pytest.raises(ValueError, match="Repeated"):
        demo.import_ids({None: ([], {"next": "a"}), "a": ([], {"next": "a"})}, "next")


@pytest.mark.parametrize("version,body,expected", [(1, "X-Page-After", True), (2, "X-Page-After", False), (1, "Follow the cursor", False)])
def test_requires_both_revision_and_header(version, body, expected):
    cards = [{"id": "a", "version": version, "body": body}]
    assert demo.reuse(cards, {("a", 1)}) is expected


@pytest.mark.parametrize("report", [{"state": "clarification_required"}, {"publication_receipt": {"decision": "held", "accepted_versions": []}}])
def test_unconfirmed_publication_stops_demo(report):
    owner = Mock()
    owner.submit_report.return_value = report
    assert not demo.publish(owner, "issues", {"experience_request": {"context_id": "test"}})


@pytest.mark.skipif(os.environ.get("ERA_RUN_ISOLATED_STORAGE_TESTS") != "yes", reason="requires a disposable PostgreSQL cluster")
def test_sdk_demo_with_local_transport(request, tmp_path):
    _, _, transport = request.getfixturevalue("profile")
    transport.seed = ("Forge", "enrol", [], [], "Follow the X-Page-After cursor on Forge lists.")
    assert demo.demo(tmp_path / "owner" / "owner-session.json")
    assert transport.counts > 0
