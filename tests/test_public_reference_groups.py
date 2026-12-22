"""Only complete batches of distinct successful public reference lookups are attestable."""

from __future__ import annotations

import hashlib
from copy import deepcopy

import pytest

from era.experience import catalog_experience, host_steps
from tests.test_catalog_host_evidence import GET

BINDING = dict(task_id="task", agent_id="agent", borrow_id="borrow")


def _batch(names=("store", "library", "stock")):
    cats = [f"{app}.list_items" for app in names]
    bound = hashlib.sha256("|".join(sorted(cats)).encode()).hexdigest()
    return [dict(GET, step=1, catalog=name, catalog_group=bound) for name in cats]


@pytest.mark.parametrize("names", [("store", "library", "stock"), ("stock", "store"), ("stock", "library", "store", "billing", "extra")])
def test_capture_preserves_each_application_and_its_later_read(names):
    rows = _batch(names)
    more = dict(step=2, operation="GET /store/items", shape="dict", status=200, nonempty=True, read_method="store.list_items")
    signed = host_steps.summarize(BINDING, rows + [more])
    assert signed["rows"] == [dict(row, count=1) for row in rows + [more]]
    assert host_steps.checked(BINDING, deepcopy(signed)) == signed
    from era.core import worker_report

    with worker_report.unbounded():
        items = catalog_experience.items(dict(BINDING, host_steps_v1=signed))
    assert len(items) == len(names)
    for app, item in zip(names, items, strict=True):
        assert f"{app}.list_items" in item["result"]
        assert ("HTTP 200" in item["result"]) == (app == "store")
        assert not any(other + ".list_items" in item["result"] for other in names if other != app)


@pytest.mark.parametrize("case", list(range(13)))
def test_ambiguous_or_incomplete_capture_rejected_on_write_and_replay(case):
    a, b, c = _batch()
    single = dict(GET, step=1)
    bad = [
        [a],
        [b, c],
        [a, c, b, single],
        [a, a, b, c],
        [a, b, dict(c, catalog_group="0" * 64)],
        [a, b, dict(c, catalog_group=True)],
        [a, b, dict(c, status=204)],
        [a, b, dict(c, step=3)],
        _batch(("store", "store")),
        [a, b, dict(c, catalog="other.list_items")],
        [single, single],
        [dict(a, operation="GET /store/items"), b, c],
        [dict(step=1, operation="GET /store/items", shape="list", status=200, nonempty=True, catalog_group=a["catalog_group"])],
    ][case]
    with pytest.raises(ValueError):
        host_steps.summarize(BINDING, bad)
    with pytest.raises(ValueError):
        host_steps.checked(BINDING, dict(event=host_steps.EVENT, binding=BINDING, rows=[dict(row, count=1) for row in bad]))


def test_single_catalog_wire_unchanged():
    assert host_steps.summarize(BINDING, [GET])["rows"] == [dict(GET, count=1)]
