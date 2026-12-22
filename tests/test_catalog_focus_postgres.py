"""Real PostgreSQL admission and replay with a reordered read catalogue."""

from __future__ import annotations

import hashlib

from era.experience import memory
from tests import test_catalog_host_evidence as lab
from tests import test_signed_step_recovery as original

profile = original.profile
pytestmark = original.pytestmark


def test_catalogue_focus_survives_owner_restart_and_respects_revocation(profile, monkeypatch):
    create, _, model = profile
    model.seed = ("invoice", "locate invoice documentation", [], [], "")
    names = "billing.find_bills,billing.list_invoices,billing.show_invoice,billing.show_notes"
    monkeypatch.setitem(lab.GET, "catalog", names)
    owner = original._owner(create)
    receipt = lab.publish(owner)
    (ref,) = receipt["admitted"]
    stored = memory.artifact_view(ref["id"])["body"]
    assert names.replace(",", ", ") in stored
    _, _, query, delivery = original._open(owner, "recipient")
    assert delivery["artifacts"] == [] and not delivery["ready_to_execute"]
    (notice,) = delivery["advisories"]
    assert not notice["executable"] and notice["mode"] == "advice_only"
    assert "billing.list_invoices, billing.show_invoice, billing.find_bills, billing.show_notes." in notice["body"]
    assert notice["content_sha256"] == hashlib.sha256(notice["body"].encode()).hexdigest()
    assert memory.artifact_view(ref["id"])["body"] == stored
    reopened = original._owner(create)
    assert reopened.dispatch("client", query) == delivery
    assert memory.revoke(ref["id"], "Withdraw synthetic observation")["revoked"]
    assert not reopened.dispatch("client", query)["advisories"]
    assert not original._owner(create).dispatch("client", query)["advisories"]
