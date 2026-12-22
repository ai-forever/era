"""Correlate timings within one operation using the standard era.metrics logger.

Enable INFO on that logger in the host to receive one JSON object per stage.
Durations use a monotonic clock. The operation key is hashed before logging.
Nested calls retain the outer correlation ID. Context follows asyncio tasks and
asyncio.to_thread; hosts starting their own thread can pass a copied context.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import logging
import math
import time


_LOG = logging.getLogger("era.metrics")
_TRACE: ContextVar[str | None] = ContextVar("era_operation_trace", default=None)
_STAGES = frozenset(
    {
        "operation",
        "snapshot_age",
        "owner_query",
        "owner_verification",
        "owner_delivery",
        "owner_report",
        "pool_pressure",
        "model_accounting",
        "catalog_read",
        "catalog_parse",
        "catalog_validate",
        "catalog_select",
        "db_wait",
        "db_hold",
        "db_read",
        "disk_write",
        "disk_fsync",
        "model_wait",
        "app_server_spawn",
        "rpc_initialize",
        "thread_setup",
        "model_turn",
        "http_client",
        "http_headers",
        "http_body",
    }
)
_COUNTS = frozenset({"bytes", "count", "retries", "rows", "busy", "waiting", "unknown", "tokens", "held", "age_seconds"})


def active() -> bool:
    """Check whether additional measurements would be recorded for this operation."""
    return _TRACE.get() is not None


def signal(row: dict, limits: dict[str, int | float]) -> tuple[str, ...]:
    """Return bounded alert codes for an operator-supplied profile, without copying trace contents."""
    if row.get("stage") not in _STAGES:
        raise ValueError("invalid_metric_stage")
    alarms = [] if row.get("ok") is True else ["stage_failure"]
    for name, threshold in limits.items():
        if name not in _COUNTS | {"elapsed_s"} or type(threshold) not in (int, float) or not math.isfinite(threshold) or threshold < 0:
            raise ValueError("invalid_metric_limit")
        n = row.get(name)
        if isinstance(n, (float, int)) and not isinstance(n, bool) and n > threshold:
            alarms.append(name)
    return tuple(sorted(alarms))


def enable_stderr() -> None:
    """Enable JSON timing records on stderr for this terminal process."""
    if not any(h.name == "era.metrics.stderr" for h in _LOG.handlers):
        handler = logging.StreamHandler()
        handler.name = "era.metrics.stderr"
        _LOG.addHandler(handler)
    _LOG.setLevel(logging.INFO)


@contextmanager
def operation_scope(operation_id: str) -> Iterator[None]:
    """Bind the outer operation for nested stages and reset it even on cancellation."""
    if _TRACE.get() is not None or not _LOG.isEnabledFor(logging.INFO):
        yield
        return
    tag = hashlib.sha256(operation_id.encode("utf-8", errors="surrogatepass")).hexdigest()
    token = _TRACE.set(tag)
    try:
        with stage("operation"):
            yield
    finally:
        _TRACE.reset(token)


def _emit(name: str, duration: float, success: bool, fields: dict[str, int]) -> None:
    trace = _TRACE.get()
    if trace is None or name not in _STAGES or not math.isfinite(duration) or duration < 0:
        return
    counts = {k: v for k, v in fields.items() if k in _COUNTS and type(v) is int and v >= 0}
    row = {"trace_id": trace, "stage": name, "elapsed_s": duration, "ok": success, **counts}
    _LOG.info("%s", json.dumps(row, separators=(",", ":"), allow_nan=False))


def observe(name: str, elapsed_s: float, **fields: int) -> None:
    """Record an already measured duration with whitelisted numeric counters."""
    if _TRACE.get() is not None:
        _emit(name, elapsed_s, True, fields)


@contextmanager
def stage(name: str, **fields: int) -> Iterator[dict[str, int]]:
    """Measure one stage and allow counters to be updated until it exits."""
    if _TRACE.get() is None:
        yield fields
        return
    start = time.perf_counter()
    try:
        yield fields
    except BaseException:
        _emit(name, time.perf_counter() - start, False, fields)
        raise
    else:
        _emit(name, time.perf_counter() - start, True, fields)
