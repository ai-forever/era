"""Resumable address projections do not mutate a single source record."""

from contextlib import closing
import json
import sqlite3

import pytest

from era.experience import address_search as search
from era.experience.beacon_addressing import resolve_address
from tests.test_address_search import address, query, catalogue
from tools.reindex import bind_index, reindex


@pytest.fixture
def snapshot(tmp_path):
    source = tmp_path / "снимок тест.json"
    index = tmp_path / "индекс тест.sqlite"
    payload = {
        "cards": [
            {"id": "0", "version": 1, "weight": 0.9, "address": address()},
            {"id": "1", "version": 3, "weight": 0.1, "beacon_json": json.dumps({"address": address("calculate sum")})},
            {"id": "2", "version": 7, "weight": 0.5, "address": address("send notice", "sender to recipient")},
        ],
        "receipts": [{"id": "1", "version": 3, "source": "opaque"}],
        "queries": [address("produce report."), address("send notice", "recipient to sender")],
    }
    source.write_text(json.dumps(payload), encoding="utf-8")
    return source, index


def test_resume_activate_rollback(snapshot):
    source, index = snapshot
    initial = source.read_bytes()
    first = reindex(source, index, batch=1, limit=1)
    assert first["indexed"] == 1 and not first["complete"] and first["comparisons"] == []
    with pytest.raises(ValueError, match="incomplete_address_index"):
        reindex(source, index, batch=1, limit=1, action="activate")
    with bind_index(source, index) as mode:
        assert mode == "legacy"
    report = reindex(source, index)
    assert report["changed"] == 1 and report["reused"] == 2 and report["complete"]
    assert report["policy"] == "legacy" and report["comparisons"][0]["after"]["ids"] == ["0"]
    for act, expected in (("activate", "active"), ("rollback", "legacy")):
        result = reindex(source, index, action=act)
        assert result["policy"] == expected
        with bind_index(source, index) as mode:
            assert search.current_mode() == mode == expected
            q = query("produce report.")
            assert resolve_address(q, catalogue(address()))["artifact_ids"] == (["0"] if act == "activate" else [])
            assert not resolve_address(q, {})["artifact_ids"]
            assert not resolve_address(q, catalogue(address("prepare invoice")))["artifact_ids"]
        assert source.read_bytes() == initial


def test_snapshot_mismatch_and_corruption_fail_closed(snapshot):
    source, index = snapshot
    reindex(source, index, action="activate")
    original = source.read_bytes()
    changed = json.loads(original)
    changed["cards"][1]["version"] += 1
    source.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="different_source"):
        reindex(source, index)
    with pytest.raises(ValueError, match="different_source"), bind_index(source, index):
        pass
    source.write_bytes(original)
    with closing(sqlite3.connect(index)) as db:
        with db:
            db.execute("UPDATE projection SET derived='{}' WHERE id='1'")
    with pytest.raises(ValueError, match="stale_or_corrupt"), bind_index(source, index):
        pass
    assert reindex(source, index, action="rollback")["policy"] == "legacy"
    assert source.read_bytes() == original


def test_ambiguous_snapshot_and_foreign_db_are_untouched(snapshot):
    source, index = snapshot
    with pytest.raises(ValueError, match="source_cannot_be_index"):
        reindex(source, source)
    with closing(sqlite3.connect(index)) as db:
        db.execute("CREATE TABLE unrelated(a INTEGER)")
    foreign = index.read_bytes()
    with pytest.raises(ValueError, match="different_index"):
        reindex(source, index)
    assert index.read_bytes() == foreign
    data = json.loads(source.read_bytes())
    data["cards"].append(data["cards"][0])
    source.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="one_active_version"):
        reindex(source, index)


def test_wrong_projection_cannot_change_resolution():
    addr = address()
    with pytest.raises(ValueError, match="projection_mismatch"), search.projection_cache([(addr, search.derived(address("prepare invoice")))]):
        pass
