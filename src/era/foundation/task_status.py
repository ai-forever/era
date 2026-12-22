"""Task state and reported outcome as stored in query protocol v2."""

from enum import StrEnum


class QueryTaskState(StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"
    INTERRUPTED = "interrupted"


class TaskOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    UNKNOWN = "unknown"
    INTERRUPTED = "interrupted"

    @classmethod
    def parse(cls, value: object) -> "TaskOutcome":
        """Parse a wire string or a typed outcome. Other domains are rejected."""
        if isinstance(value, cls):
            return value
        if type(value) is str:
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError("invalid_task_outcome")

    def closed_state(self) -> QueryTaskState:
        """Map the reported task outcome to its terminal query state."""
        return QueryTaskState.INTERRUPTED if self is TaskOutcome.INTERRUPTED else QueryTaskState.COMPLETE
