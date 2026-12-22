"""Independent, non-executable references for explicitly required services in a compound request."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal

from ..foundation.runtime_io import digest, is_sha256
from .instruction_review import _project
from .scoped_channel import shared_channel, shared_references
from .situation_fragments import TaskFragments, literal_positions
from .situation_schema import SCOPED_FIELDS, SCOPED_POLICY, SituationEncodingError

Reviewer = Callable[[Literal["fa", "verifier"], dict], dict]

# Any explicit prohibition or open choice precludes this extra reference path.
_VETO = re.compile(
    r"(?i)(?<!\w)(?:not|no|never|nor|avoid|except|without|only|instead|forbid(?:den)?|prohibit(?:ed)?|"
    r"optional(?:ly)?|either|or|unless|alternatively|if|don['’]t|cannot|can['’]t|mustn['’]t|"
    r"нельзя|не|ни|без|запрещено|запрещается|кроме|только|или|либо|если|вместо)(?!\w)"
)


def response_format() -> dict:
    """Build the schema for independent scoped catalogue review."""
    item = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "fragment_id": {"type": "string"}},
        "required": ["name", "fragment_id"],
        "additionalProperties": False,
    }
    props = {
        "decision": {"type": "string", "enum": ["public_catalogs", "abstain"]},
        "targets": {"type": "array", "items": item},
    }
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "era_scoped_public_apps_v1", "strict": True, "schema": schema}}


def _label(text: str) -> str:
    if not isinstance(text, str) or not text.strip() or max(len(text), len(text.casefold())) > 240:
        raise ValueError("invalid_scope_label")
    return " ".join(text.casefold().split())


def _anchors(f: TaskFragments, reading: dict, *, displaced: list[bool] | None = None) -> list[tuple[str, int, int]]:
    """An incorrectly placed subquestion may not create a new obligation or authorize a service."""
    try:
        _project(f, reading)
    except SituationEncodingError as exc:
        # Even here the native validator already checked the full top-level evidence.
        # Nothing about subquestion execution is repaired, retried or returned.
        if str(exc) != "ungrounded_subquestion_constraint":
            raise
        if displaced is not None:
            displaced.append(True)
    if reading["requested_sources"] != [] or reading["unresolved_discriminators"] != []:
        return []
    parts = reading["subquestions"]
    constraints = [_label(c) for c in reading["constraints"]]
    if not isinstance(parts, list) or not 2 <= len(parts) <= 8 or not constraints:
        return []
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"goal", "relation", "constraints", "fragment_id"}:
            return []
        f.resolve(part["fragment_id"])
        _label(part["goal"])
        _label(part["relation"])
        if not isinstance(part["constraints"], list) or len(part["constraints"]) > 64 or any(_label(c) not in constraints for c in part["constraints"]):
            return []
    found = []
    for item in reading["constraint_evidence"]:
        if "channel" in item and (
            item.get("mode") != "required"
            or len(_label(item["channel"])) > 120
            or not item["channel"].isprintable()
            or len(literal_positions(_label(item["channel"]), item["constraint"])) != 1
        ):
            return []
        span = f.constraint_span(_label(item["constraint"]), item["fragment_id"])
        found.append((span["fragment_id"], span["match_start"], span["match_end"]))
    return sorted(found)


def _apps(f: TaskFragments, answer: dict, anchors: list[tuple[str, int, int]]) -> list[str]:
    if not isinstance(answer, dict) or set(answer) != {"decision", "targets"} or answer["decision"] != "public_catalogs":
        return []
    targets = answer["targets"]
    if not isinstance(targets, list) or not 2 <= len(targets) <= len(anchors):
        return []
    result: set[str] = set()
    end = -1
    for target in targets:
        if not isinstance(target, dict) or set(target) != {"name", "fragment_id"}:
            return []
        name = target["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z_]{0,39}", name) or name.lower() in result:
            return []
        fid = target["fragment_id"]
        item = f.resolve(fid)
        hits = literal_positions(name, item["source_quote"])
        if len(hits) != 1:
            return []
        a, b = hits[0]
        a, b = a + item["start"], b + item["start"]
        if a < end or f.task_text[a:b] != name or not any(k == fid and lo <= a < b <= hi for k, lo, hi in anchors):
            return []
        result.add(name.lower())
        end = b
    return sorted(result)


def prove(f: TaskFragments, scope: str, base: dict, first: dict, second: dict, error: SituationEncodingError, review: Reviewer) -> dict | None:
    """Gather two blind votes without access to memory, previous answers or each other."""
    if not is_sha256(scope) or error.catalog_evidence is not None or _VETO.search(f.task_text):
        return None
    if any(base.get(k) for k in ("constraints", "source_conflicts", "unresolved_discriminators", "batch_restriction", "selected_address", "route_choices")):
        return None
    if any(k.startswith("source.") for k in base.get("facts", {})):
        return None
    if str(error) == "independent_readings_disagree":
        if not error.disagreement_fields or not set(error.disagreement_fields) <= SCOPED_FIELDS:
            return None
    elif str(error) != "ungrounded_subquestion_constraint" or error.disagreement_fields:
        return None
    try:
        displaced: list[bool] = []
        one, two = _anchors(f, first, displaced=displaced), _anchors(f, second, displaced=displaced)
        if not one or not two or first["action_fragment_id"] != second["action_fragment_id"]:
            return None
        required = None
        if one != two or sorted(map(_label, first["constraints"])) != sorted(map(_label, second["constraints"])):
            paired = shared_channel(f, first, second)
            if paired is not None:
                one, required = paired
            elif len(displaced) == 2 and str(error) == "ungrounded_subquestion_constraint":
                common = shared_references(f, first, second)
                if not common:
                    return None
                one = common
            else:
                return None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    fa = review("fa", {"fragments": f.items})
    verifier = review("verifier", {"fragments": f.items})
    if fa != verifier:
        return None
    try:
        apps = _apps(f, fa, one)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if not apps or (required is not None and (len(apps) != 2 or required not in fa["targets"])):
        return None
    return {
        "policy": SCOPED_POLICY,
        "apps": apps,
        "scope_sha256": scope,
        "task_sha256": f.task_sha256,
        "target_review_sha256": digest([SCOPED_POLICY, scope, f.task_sha256, [fa, verifier]]),
    }
