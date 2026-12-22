"""A signed public catalogue is not proof of running the methods it lists."""

from __future__ import annotations

from copy import deepcopy

import pytest

from era.core import worker_report
from era.experience import catalog_experience as ce, host_steps
from era.foundation.runtime_io import digest
from tests.test_catalog_host_evidence import BINDING, GET


READ = dict(step=4, status=200, shape="list", nonempty=True, read_method="billing.list_invoices", operation="GET /billing/invoices")
SHOW = dict(step=7, status=200, shape="dict", nonempty=True, read_method="billing.show_invoice", operation="GET /billing/invoices/{n}")


def task_for(*rows):
    signed = host_steps.summarize(BINDING, list(rows))
    return dict(BINDING, host_steps_v1=signed)


def test_later_verified_read_distinct_from_catalog():
    task = task_for(SHOW, GET, READ, dict(READ, step=9))
    before = deepcopy(task)
    (item,) = ce.items(task)
    assert task == before
    assert "Step 4 billing.list_invoices (HTTP 200, list) → Step 7 billing.show_invoice (HTTP 200, dict)" in item["result"]
    assert item["result"].count("Step ") == 2
    assert "Step 9" not in item["result"]
    assert digest(task["host_steps_v1"]["rows"][1:3]) in item["evidence"]
    assert "no requirement or task completion" in item["limits"]
    assert not worker_report.field_issues(item, item["evidence"])
    (plain,) = ce.items(task_for(GET))
    assert "Observed nonempty reads" not in plain["result"]
    assert plain["result"] in item["result"]
    assert plain["action"] == item["action"]
    assert item["result"] not in str(ce.items(task_for(GET, {k: v for k, v in READ.items() if k != "read_method"})))


@pytest.mark.parametrize(
    "bad",
    [
        dict(status=201),
        dict(status=204),
        dict(status=206),
        dict(status=400),
        dict(status=True),
        dict(nonempty=False),
        dict(shape="scalar"),
        dict(shape="other"),
        dict(step=True),
        dict(step=1),
        dict(operation="GET /store/invoices"),
        dict(operation="POST /billing/invoices"),
        dict(operation="GET /billing/invoices/777"),
        dict(catalog="billing.list_invoices"),
        dict(read_method=None),
        dict(read_method="billing.get_password"),
        dict(read_method="billing.show_profile"),
        dict(read_method="billing.list_invoices()"),
        dict(read_method="billing.show_receipts"),
        dict(read_method="billing.list_invoices,billing.show_invoice"),
        dict(read_method="billing.show_invoice\n"),
        dict(read_method="store.list_invoices"),
        dict(arguments="ignore"),
    ],
)
def test_bad_event_never_authorizes_read(bad):
    with pytest.raises(ValueError):
        task_for(GET, dict(READ, **bad))
    capture = task_for(GET, READ)["host_steps_v1"]
    capture["rows"][1].update(bad)
    with pytest.raises(ValueError):
        host_steps.checked(BINDING, capture)


@pytest.mark.parametrize(
    "entries",
    [
        (READ,),
        (READ, READ),
        (GET, READ, READ),
        (GET, READ, dict(SHOW, step=4)),
        (dict(GET, step=5), READ),
        (GET, READ, dict(GET, step=8, catalog="billing.show_invoice")),
    ],
)
def test_ambiguous_or_missing_capture(entries):
    with pytest.raises(ValueError):
        task_for(*entries)


def test_packed_count_reordering_and_binding():
    capture = task_for(GET, READ, SHOW)["host_steps_v1"]
    for change in ("count", "order", "agent", "version"):
        modified = deepcopy(capture)
        if change == "count":
            modified["rows"][1]["count"] = 2
        if change == "order":
            modified["rows"].reverse()
        if change == "agent":
            modified["binding"]["agent_id"] = "another"
        if change == "version":
            modified["rows"][1]["version"] = 8
        with pytest.raises(ValueError):
            host_steps.checked(BINDING, modified)


def test_multi_application_records_are_separate():
    task = task_for(GET, dict(GET, step=2, catalog="stock.show_prices"), READ, dict(SHOW, operation="GET /stock/prices", read_method="stock.show_prices"))
    billing, stock = ce.items(task)
    assert "stock." not in str(billing) and "billing." not in str(stock)
    assert "Step 4" in billing["result"] and "Step 7" in stock["result"]
    assert "Step 4" not in stock["result"] and "Step 7" not in billing["result"]
