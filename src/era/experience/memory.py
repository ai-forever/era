"""Compatible entry points for memory selection, mutation, and snapshots."""

from __future__ import annotations

from ..models import llm as llm
from era.experience import memory_reads
from era.experience.memory_reads import (
    READABLE as READABLE,
    _tokens as _tokens,
    _valid_pre as _valid_pre,
    artifact_view as artifact_view,
    bm25_rank,
    check_pre as check_pre,
    current_situation as current_situation,
    existing_experience as existing_experience,
    situation_scope as situation_scope,
)
from era.experience.memory_mutations import (
    INJECTION_WARNING as INJECTION_WARNING,
    create_artifact as create_artifact,
    injection_flags as injection_flags,
    maybe_promote as maybe_promote,
    revoke as revoke,
    update_outcome_zone as update_outcome_zone,
)
from era.experience.memory_snapshots import rollback as rollback, snapshot as snapshot
from era.experience.memory_typing import (
    BEACON_TYPING_SYSTEM as BEACON_TYPING_SYSTEM,
    _typify_runtime_context as _typify_runtime_context,
    typify as typify,
    typing_response_format as typing_response_format,
)
from era.experience.memory_situation import (
    SITUATION_ENCODING_SCHEMA as SITUATION_ENCODING_SCHEMA,
    SituationEncodingError as SituationEncodingError,
    resolve_situation as resolve_situation,
    situation_response_format as situation_response_format,
)


def resolve_class(task_text: str, env: str = "общая") -> dict:
    """Resolve a known task class or record the model's justified new class."""
    return memory_reads.resolve_class(task_text, env, rank=bm25_rank)


def slice_for(
    class_key: str,
    env: str = "",
    budget: int | None = None,
    kinds: list[str] | None = None,
    query: str = "",
    agent_env: str = "",
    agent_id: str = "",
    *,
    eligible_versions: dict[str, int] | None = None,
    query_enabled: bool = True,
    situation: dict | None = None,
    trace: dict | None = None,
) -> list[dict]:
    """Select eligible memory, honoring the public scorer used by earlier clients."""
    return memory_reads.slice_for(
        class_key,
        env,
        budget,
        kinds,
        query,
        agent_env,
        agent_id,
        eligible_versions=eligible_versions,
        query_enabled=query_enabled,
        situation=situation,
        trace=trace,
        rank=bm25_rank,
    )
