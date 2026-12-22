"""Confirm a single missing mandatory input without relaxing any competing claim."""

from __future__ import annotations

import re
from collections.abc import Callable
from copy import deepcopy

from ..foundation.runtime_io import digest
from .instruction_alignment import ConfirmAlignment, Reader, align
from .situation_fragments import TaskFragments, literal_positions

ConfirmSource = Callable[[Reader, dict], dict]
_POLICY = "mandatory-source-confirmation-v1"
_COORDINATES = ("goal", "relation", "subquestions")


def target_format() -> dict:
    """Describe the structured decision and its supporting task fragments."""
    props = {
        "decision": {"type": "string", "enum": ["target_app", "abstain"]},
        "name": {"type": "string", "maxLength": 240},
        "fragment_id": {"type": "string", "maxLength": 25},
        "action_fragment_id": {"type": "string", "maxLength": 25},
    }
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "era_reference_target_v1", "strict": True, "schema": schema}}


def confirm_target_app(f: TaskFragments, action: str, review: ConfirmSource) -> dict | None:
    """A missing source on both sides can only yield a reference after two new blind readings."""

    def read(role: Reader) -> dict:
        return review(role, {"fragments": f.items, "action_fragment_id": action})

    one, two = read("fa"), read("verifier")
    if not isinstance(one, dict) or not isinstance(two, dict) or one != two or set(one) != {"decision", "name", "fragment_id", "action_fragment_id"}:
        return None
    if one["decision"] != "target_app" or one["action_fragment_id"] != action:
        return None
    name = one["name"]
    ids = [row["fragment_id"] for row in f.items]
    fid = one["fragment_id"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,239}", name) or fid not in ids or action not in ids:
        return None
    if ids.index(action) - ids.index(fid) not in (0, 1):
        return None
    matches = literal_positions(name, f.task_text)
    if len(matches) != 1:
        return None
    a, b = matches[0]
    span = f.resolve(fid)
    if not (span["start"] <= a < b <= span["end"]) or f.task_text[a:b] != name:
        return None
    return dict(app=name.lower(), task_sha256=f.task_sha256, readers=[False, False], target_review_sha256=digest([one, two]))


def source_format(request: dict) -> dict:
    """A reviewer can keep the exact, action-bound input or decline. No editing or deletion."""
    props = {
        "proposal_sha256": {"type": "string", "enum": [request["proposal_sha256"]]},
        "decision": {"type": "string", "enum": ["mandatory_input", "clarify"]},
        "source_name": {"type": "string", "maxLength": 240},
        "source_kind": {"type": "string", "maxLength": 240},
        "source_fragment_id": {"type": "string", "maxLength": 25},
        "action_fragment_id": {"type": "string", "maxLength": 25},
    }
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "era_mandatory_source_v1", "strict": True, "schema": schema}}


def _binding(scope: str, task: str, readings: list[str], projection: dict, restrictions: list[str], action: dict, coverage: list[dict], source: dict) -> dict:
    return {
        "policy": _POLICY,
        "scope_sha256": scope,
        "task_sha256": task,
        "readings_sha256": digest(readings),
        "address": {k: projection[k] for k in _COORDINATES},
        "restrictions": restrictions,
        "action": action,
        "coverage": coverage,
        "source": source,
    }


def _yes(binding: dict, role: Reader) -> dict:
    # Each role must answer its own challenge, even for an identical instruction.
    source = binding["source"]
    return {
        "proposal_sha256": digest([role, binding]),
        "decision": "mandatory_input",
        "source_name": source["name"],
        "source_kind": source["kind"],
        "source_fragment_id": source["fragment_id"],
        "action_fragment_id": binding["action"]["fragment_id"],
    }


def _receipt(binding: dict) -> dict:
    return {"policy": _POLICY, "fa": _yes(binding, "fa"), "verifier": _yes(binding, "verifier")}


def valid_source_review(result: dict, receipt: object) -> bool:
    """Rebuild the two expected ballots from the original seals and the accepted address."""
    proof = result["encoding_evidence"]
    review = proof["review"]
    if (
        len(review["sources"]) != 1
        or "channels" in review
        or proof["constraint_evidence"]
        or result.get("unresolved_discriminators") != []
        or "subquestions" not in result
        or result["allow_fallback"]
        or not result["goal"]
        or review["fa"] == review["verifier"]
    ):
        return False
    expected = _binding(
        proof["scope_sha256"],
        proof["task_sha256"],
        [review["fa"], review["verifier"]],
        result,
        result["constraints"],
        review["action"],
        review["coverage"],
        review["sources"][0],
    )
    return receipt == _receipt(expected)


def confirm_omission(
    f: TaskFragments,
    base: dict,
    left: dict,
    right: dict,
    readings: list[str],
    confirm: ConfirmSource,
    confirm_alignment: ConfirmAlignment | None,
) -> tuple[dict, dict | None, dict] | None:
    """Only one literal, one action anchor, no competing input, condition or channel.

    Address agreement remains a separate prerequisite. A tentative comparison
    cannot reach memory or discard the named input if either reviewer abstains.
    """
    if sorted([len(left["sources"]), len(right["sources"])]) != [0, 1]:
        return None
    if any(not p["goal"] or p["labels"] or p["unresolved_discriminators"] for p in (left, right)):
        return None
    source = (left["sources"] or right["sources"])[0]
    action = left["action"]
    # A model ballot cannot replace a known source identity. Absence of the
    # fact never establishes availability or satisfies a card precondition.
    known_id = base.get("facts", {}).get(f"source.{source['kind']}.id")
    if known_id is not None and known_id != source["name"]:
        return None
    if literal_positions(source["name"], f.task_text) != [(source["match_start"], source["match_end"])]:
        return None
    # A preceding context clause may establish the only target. Never move a
    # witness across an intervening clause or silently attach it to another action.
    ids = [row["fragment_id"] for row in f.items]
    if ids.index(action["fragment_id"]) - ids.index(source["fragment_id"]) not in (0, 1):
        return None
    if any(s["fragment_id"] != action["fragment_id"] for p in (left, right) for s in [*p["subquestions"], *p["coverage"]]):
        return None
    # Compare intact coordinates under the sole possible input. If they differ,
    # use the existing address protocol, including its independent confirmations.
    candidate = {**left, "sources": [source]}
    other = {**right, "sources": [source]}
    alignment = None
    if candidate != other:
        resolved = align(f, base, candidate, other, confirm_alignment)
        if resolved is None:
            return None
        candidate, alignment = resolved
    binding = _binding(f.scope_sha256, f.task_sha256, readings, candidate, sorted(set(base.get("constraints", []))), action, candidate["coverage"], source)
    expected = _receipt(binding)

    def ballot(role: Reader) -> dict:
        proposal = expected[role]["proposal_sha256"]
        context = deepcopy(binding)
        if role == "verifier":
            # Independently re-extract from the instruction, without even the
            # candidate name, kind, fragment selection or the other role's ballot.
            del context["source"]
        return confirm(role, {"proposal_sha256": proposal, "binding": context, "fragments": f.items})

    fa, verifier = ballot("fa"), ballot("verifier")
    if type(fa) is not dict or type(verifier) is not dict or fa != expected["fa"] or verifier != expected["verifier"]:
        return None
    return candidate, alignment, expected
