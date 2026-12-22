"""Process-local paths, model role labels and retrieval defaults."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Iterator, Mapping

from .llm_errors import LLMConfigError


def process_domain_settings() -> dict[str, str]:
    """Capture the three learning options at an operation or legacy entry point."""
    names = ("ERA_CONDENSE_MIN_CO", "ERA_JOURNAL_EVIDENCE_CHARS", "ERA_PRACTICE_PROTOCOL")
    return {name: value for name in names if (value := os.environ.get(name)) is not None}


def exam_input_revision() -> str | None:
    """Read the current host attestation again whenever an exam verifies its source."""
    return os.environ.get("ERA_EXAM_INPUT_SHA256")


def exam_input_files_json() -> str:
    """Read the current declared file list, retaining malformed values for normal validation."""
    return os.environ.get("ERA_EXAM_INPUT_FILES_JSON", "[]")


def ticker_enabled() -> bool:
    """Read the host's decision when a maintenance ticker is explicitly started."""
    return os.environ.get("ERA_TICKER", "1") != "0"


def redact_model_credentials(text: str) -> str:
    """Remove configured credentials from one journal text value before it is stored."""
    for name in ("OPENROUTER_API_KEY", "ERA_LLM_API_KEY", "ERA_API_KEY", "ERA_PG_PASSWORD", "PGPASSWORD", "OPENAI_API_KEY"):
        key = os.environ.get(name)
        if key and key in text:
            if len(key) < 8:
                text = re.sub(r"(?<!\w)" + re.escape(key) + r"(?!\w)", "[redacted]", text)
            else:
                text = text.replace(key, "[redacted]")
    return text


_SETTINGS_LOCK = RLock()
_process_settings = None
_SETTINGS_NAMES = {
    "DATA_DIR",
    "PROFILE",
    "DB_PATH",
    "OUTPUTS_DIR",
    "FILE_READ_ROOTS",
    "LLM_SCOPE_MAX_CALLS",
    "LLM_SCOPE_MAX_TOKENS",
    "LLM_SCOPE_TIMEOUT_S",
    "USER_NAME",
    "FTS_CANDIDATE_THRESHOLD",
    "FTS_CANDIDATE_LIMIT",
}
# Legacy core readers import these module attributes. Publish one complete set
# on explicit owner selection, or on first access by an existing direct caller.
DATA_DIR: Path
DB_PATH: Path
OUTPUTS_DIR: Path
PROFILE: str
FILE_READ_ROOTS: list[Path]
LLM_SCOPE_MAX_CALLS: int
LLM_SCOPE_MAX_TOKENS: int
LLM_SCOPE_TIMEOUT_S: float
USER_NAME: str
FTS_CANDIDATE_THRESHOLD: int
FTS_CANDIDATE_LIMIT: int


def _local(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("invalid_local_configuration")
    return value


def _llm_number(env: Mapping[str, str], name: str, default: float, cast: type[int] | type[float] = float) -> int | float:
    try:
        return cast(env.get(name) or default)
    except (TypeError, ValueError, OverflowError):
        raise LLMConfigError("Invalid numeric model configuration") from None


def configure_process(env: Mapping[str, str], *, data_dir: Path | None = None) -> None:
    """Select the immutable root of this process before opening core resources.

    An explicit owner root always uses its unqualified era.db. Legacy callers
    can select an environment-defined root and profile on first settings access.
    """
    global _process_settings
    with _SETTINGS_LOCK:
        if _process_settings is not None:
            # A caller may temporarily override/delete individual legacy
            # module attributes. Restore missing ones from the selected root.
            if not _process_settings.keys() <= globals().keys():
                for name, value in _process_settings.items():
                    globals().setdefault(name, value)
            if data_dir is not None and (
                globals()["DB_PATH"].resolve() != data_dir.resolve() / "era.db" or globals()["DATA_DIR"].resolve() != data_dir.resolve()
            ):
                raise RuntimeError("standalone_owner_requires_separate_process_for_this_root")
            return
        root = data_dir if data_dir is not None else Path(env.get("ERA_DATA_DIR", Path.home() / ".era" / "data"))
        profile = "" if data_dir is not None else (env.get("ERA_PROFILE") or "").strip()
        if profile and not all(c.isalnum() or c in "-_" for c in profile):
            raise ValueError("invalid_era_profile")
        local_path = root / "era.local.json"
        local = _local(local_path)
        roots = json.loads(env["ERA_FILE_READ_ROOTS_JSON"]) if "ERA_FILE_READ_ROOTS_JSON" in env else local.get("file_read_roots", [])
        if not isinstance(roots, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in roots):
            raise ValueError("file_read_roots_must_be_absolute_paths")
        _process_settings = dict(
            DATA_DIR=root,
            PROFILE=profile,
            OUTPUTS_DIR=root / "era-outputs",
            DB_PATH=root / (f"era-{profile}.db" if profile else "era.db"),
            FILE_READ_ROOTS=[Path(p) for p in roots],
            LLM_SCOPE_MAX_CALLS=_llm_number(env, "ERA_LLM_SCOPE_MAX_CALLS", 64, int),
            LLM_SCOPE_MAX_TOKENS=_llm_number(env, "ERA_LLM_SCOPE_MAX_TOKENS", 200000, int),
            LLM_SCOPE_TIMEOUT_S=_llm_number(env, "ERA_LLM_SCOPE_TIMEOUT_S", 900),
            USER_NAME=env.get("ERA_USER") or local.get("user_name") or "owner",
            FTS_CANDIDATE_THRESHOLD=max(1, int(env.get("ERA_FTS_CANDIDATE_THRESHOLD") or 2000)),
            FTS_CANDIDATE_LIMIT=max(16, int(env.get("ERA_FTS_CANDIDATE_LIMIT") or 256)),
        )
        globals().update(_process_settings)


def __getattr__(name: str) -> Path | str | list[Path] | int | float:
    if name not in _SETTINGS_NAMES:
        raise AttributeError(name)
    configure_process(os.environ)
    return globals()[name]


# ModelRoleTransport binds actual model IDs for each operation. Unbound role
# labels are useful in offline configuration but cannot dispatch a model.
MODEL_STRONG = "fa"
MODEL_FAST = "fa"
FOUNDATION_MODEL = "fa"
MODEL_LADDER = {"лёгкая": "worker", "средняя": "worker", "сильная": "worker"}
JUDGE_MODELS = {name: "judge" for name in ("strict", "practical", "context")}
VERIFIER_MODEL = "verifier"


@dataclass(frozen=True)
class RoleModels:
    """Model identities used by core prompts and persisted review evidence."""

    strong: str
    fast: str
    foundation: str
    verifier: str
    worker_tiers: tuple[tuple[str, str], ...]
    judge_panel: tuple[tuple[str, str], ...]

    @property
    def ladder(self) -> dict[str, str]:
        """Return a copy of the worker model selection for each tier."""
        return dict(self.worker_tiers)

    @property
    def judges(self) -> dict[str, str]:
        """Return a copy of the model selections for the judge panel."""
        return dict(self.judge_panel)


_ACTIVE_MODELS: ContextVar[RoleModels | None] = ContextVar("era_core_role_models", default=None)


def role_models() -> RoleModels:
    """Return the active operation's model choices or the unbound core labels."""
    return _ACTIVE_MODELS.get() or RoleModels(
        MODEL_STRONG,
        MODEL_FAST,
        FOUNDATION_MODEL,
        VERIFIER_MODEL,
        tuple(MODEL_LADDER.items()),
        tuple(JUDGE_MODELS.items()),
    )


@contextmanager
def bind_role_models(models: RoleModels) -> Iterator[None]:
    """Bind immutable choices to this execution context, including asyncio.to_thread."""
    token = _ACTIVE_MODELS.set(models)
    try:
        yield
    finally:
        _ACTIVE_MODELS.reset(token)


# Only the host grants native tools to an external worker.
EXECUTOR_TOOLS: list[str] = []
AGENT_CLEARANCES: list[str] = []
POPULATION_LIMIT_DEFAULT = 10

W_AUTHOR, W_UTILITY, W_STRUCT = 0.4, 0.4, 0.2
W_FLOOR = 0.05
PPR_ALPHA = 0.15
PPR_ITers = 30

KNOWLEDGE_WINDOW_DAYS = 365
KNOWLEDGE_DECAY_DAYS = 90

# Experience admission states

ST_NEW, ST_VERIFIED, ST_PROVEN, ST_CANON = "новый", "верифицированный", "апробированный", "канон"
ST_MINORITY, ST_REJECTED, ST_QUARANTINE = "меньшинство", "отклонён", "карантин"
READABLE_ARTIFACT_STATUSES = (ST_VERIFIED, ST_PROVEN, ST_CANON, ST_MINORITY)

PROVEN_MIN_CLOSED_OK = 2
CANON_MIN_CLOSED_OK = 3
CANON_MIN_DISTINCT_BORROWERS = 2

BORROW_TTL_HOURS = 24
SLICE_DEFAULT_BUDGET = 6
SLICE_MAX_BUDGET = 20
# FTS5 bounds candidates before Python ranking on large classes. Address, preconditions, status and weight still govern selection.

POLYGON_REGRESS_TOLERANCE = 0.0


def ensure_dirs() -> None:
    """Create the configured data and output directories for the active installation."""
    configure_process(os.environ)
    for name in ("DATA_DIR", "OUTPUTS_DIR"):
        globals()[name].mkdir(parents=True, exist_ok=True)
