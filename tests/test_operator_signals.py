"""Only correlated, allowlisted signals reach the owner logger."""

import json
import logging

import pytest

from era.foundation import operation_metrics as metrics


def test_diagnostics_follow_one_request_confirm_recovery_and_never_emit_keys(caplog):
    with caplog.at_level(logging.INFO, logger="era.metrics"), metrics.operation_scope("private-id"):
        with metrics.operation_scope("nested"):
            metrics.observe("pool_pressure", 0.4, waiting=2, busy=4, unrelated=123)
            metrics.observe("model_accounting", 0.0, unknown=1)
            metrics.observe("pool_pressure", 0.01, waiting=0, busy=0)
    rows = [json.loads(r.message) for r in caplog.records if r.name == "era.metrics"]
    assert len({r["trace_id"] for r in rows}) == 1
    assert "private-id" not in caplog.text and "unrelated" not in caplog.text and "tokens" not in rows[1]
    limits = {"elapsed_s": 0.2, "waiting": 1, "unknown": 0}
    assert [metrics.signal(r, limits) for r in rows[:3]] == [("elapsed_s", "waiting"), ("unknown",), ()]
    with pytest.raises(ValueError):
        metrics.signal(rows[0], {"unknown": float("nan")})
