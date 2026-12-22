"""Local wall-clock measurements. Only the fixed numeric fields enter operation records."""

import sys
import time
from ..foundation.operation_metrics import observe


_STAGES = frozenset({"app_server_spawn", "rpc_initialize", "thread_setup", "model_turn", "http_client", "http_headers", "http_body"})


def safe_stage_timings(values: object) -> dict[str, float]:
    """Keep only recognized stage names and finite nonnegative durations."""
    if not isinstance(values, dict):
        return {}
    return {name: value for name, value in values.items() if name in _STAGES and type(value) in (float, int) and 0 <= value <= sys.float_info.max}


class StageTimings:
    def __init__(self) -> None:
        self.durations: dict[str, float] = {}
        self.stage: str | None = None
        self.started = 0.0

    def start(self, stage: str) -> None:
        """Close the previous stage before timing the next one."""
        now = time.perf_counter()
        if self.stage is not None:
            self.durations[self.stage] = now - self.started
            observe(self.stage, self.durations[self.stage], count=1)
        self.stage, self.started = stage, now

    def snapshot(self) -> dict[str, float]:
        """Close the final stage once and return a copy for a terminal receipt."""
        if self.stage is not None:
            self.durations[self.stage] = time.perf_counter() - self.started
            observe(self.stage, self.durations[self.stage], count=1)
            self.stage = None
        return self.durations.copy()
