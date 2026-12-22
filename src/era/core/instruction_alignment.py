"""Conservative agreement on independently grounded instruction addresses.

This module never sees the memory catalog. Normalize only role notation and
redundant references to the identical root. A change of perspective requires
two fresh, independent confirmations of one complete original reading.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
import re
from typing import Literal

from ..foundation.runtime_io import digest, is_sha256
from .situation_fragments import TaskFragments, literal_positions

Reader = Literal["fa", "verifier"]
ConfirmAlignment = Callable[[Reader, dict], dict]
_COORDINATES = ("goal", "relation", "subquestions")
_DELEGATE = re.compile(r"(agent|assistant) (?:for|on behalf of) (?:user|requester)")
_POLICY = "independent-address-alignment-v1"


def _coordinates(item: dict) -> dict:
    return {k: item[k] for k in _COORDINATES}


def _role(relation: str) -> str:
    # Preserve the actor, direction, and every non-generic role distinction.
    match = _DELEGATE.fullmatch(relation)
    return f"{match[1]} for requester" if match else relation


def _parts(reading: dict) -> list[dict]:
    """Remove at most the exact, unrestricted root repeated as a subquestion."""
    root = dict(reading["action"], goal=reading["goal"], relation=reading["relation"], constraints=[])
    return [p for p in reading["subquestions"] if p != root]


def _equivalent(left: dict, right: dict) -> bool:
    return left["goal"] == right["goal"] and _role(left["relation"]) == _role(right["relation"]) and _parts(left) == _parts(right)


def _perspective(f: TaskFragments, a: dict, b: dict) -> bool:
    """Check that the only contested labels describe one previously named object.

    A reading can describe the executor/recipient rather than the structural
    container-to-member relationship, or omit the already named parent type.
    No alternative operation, object, participant direction or secondary
    deliverable is selectable. The extra qualifier needs its own source anchor.
    """
    extras = _parts(a)
    if not extras or extras != _parts(b):
        return False
    if not a["coverage"] or any(row["fragment_id"] != a["action"]["fragment_id"] for row in [*a["coverage"], *extras]):
        return False
    detailed, short = sorted((a, b), key=lambda v: (-len(v["goal"].split()), v["relation"]))
    words = detailed["goal"].split()
    if len(words) != 3 or len(set(words)) != 3 or not all(word.isalpha() for word in words):
        return False
    verb, parent, target = words
    if parent in {"no", "not", "never", "without", "except", "all", "only", "any", "forbidden", "non"}:
        return False
    relation = f"{parent} to {target}"
    if short["goal"] == detailed["goal"]:
        roles = {a["relation"], b["relation"]}
        if relation not in roles or not any(_DELEGATE.fullmatch(r) for r in roles):
            return False
    elif short["goal"] != f"{verb} {target}" or a["relation"] != relation or b["relation"] != relation:
        return False
    hits = []
    for row in f.items:
        if row["fragment_id"] == a["action"]["fragment_id"]:
            break
        parents = literal_positions(parent, row["text"])
        targets = literal_positions(target, row["text"])
        if parents and targets:
            hits.append(len(parents) == len(targets) == 1 and parents[0][1] <= targets[0][0])
    return hits == [True]


def alignment_format(request: dict) -> dict:
    """The reviewers may select one unedited alternative or expressly decline."""
    choices = [option["choice_sha256"] for option in request["payload"]["options"]]
    props = {
        "proposal_sha256": {"type": "string", "enum": [request["proposal_sha256"]]},
        "choice_sha256": {"type": "string", "enum": ["clarify", *choices]},
    }
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "era_instruction_alignment_v1", "strict": True, "schema": schema}}


def _receipts(proposal: str, selected: str) -> dict:
    return {role: digest([_POLICY, role, proposal, selected]) for role in ("fa", "verifier")}


def valid_alignment(result: dict, receipt: object) -> bool:
    """Verify the method and proof fields of the stored alignment receipt."""
    if not isinstance(receipt, dict) or receipt.get("choice_sha256") != digest(_coordinates(result)):
        return False
    if receipt.get("method") == "equivalent":
        return set(receipt) == {"method", "choice_sha256"}
    proposal = receipt.get("proposal_sha256")
    return (
        set(receipt) == {"method", "choice_sha256", "proposal_sha256", "confirmations"}
        and receipt.get("method") == "dual_confirmation"
        and isinstance(proposal, str)
        and is_sha256(proposal)
        and receipt["confirmations"] == _receipts(proposal, receipt["choice_sha256"])
    )


def align(
    fragments: TaskFragments,
    base: dict,
    left: dict,
    right: dict,
    confirm: ConfirmAlignment | None,
) -> tuple[dict, dict] | None:
    """Both inputs are strict projections. Never vote on obligations or missing evidence."""
    if not left["goal"] or not right["goal"] or left["labels"] or left["unresolved_discriminators"]:
        return None
    if any(left[k] != right[k] for k in left if k not in _COORDINATES):
        return None
    if _equivalent(left, right):
        # Symmetric, including when only one reader enumerated the main action.
        # Keep a complete original interpretation, never splice labels.
        # A fresh task scope changes fragment IDs. Never use their hashes to pick
        # a spelling, which would make the functional address vary across runs.
        selected = min((left, right), key=lambda x: (len(x["subquestions"]), x["relation"] != _role(x["relation"]), x["relation"]))
        return selected, dict(method="equivalent", choice_sha256=digest(_coordinates(selected)))
    if confirm is None or not _perspective(fragments, left, right):
        return None
    choices = {digest(_coordinates(item)): item for item in (left, right)}
    if len(choices) != 2:
        return None
    payload = {
        "policy": _POLICY,
        "scope_sha256": fragments.scope_sha256,
        "task_sha256": fragments.task_sha256,
        "fragments": fragments.items,
        "action_fragment_id": left["action"]["fragment_id"],
        "restrictions": base.get("constraints", []),
        "sources": left["sources"],
        "coverage": left["coverage"],
        "options": [dict(choice_sha256=h, **_coordinates(choices[h])) for h in sorted(choices)],
    }
    proposal = digest(payload)
    request = dict(proposal_sha256=proposal, payload=payload)
    # Neither role sees the other role's ballot or who authored an option.
    fa = confirm("fa", deepcopy(request))
    verifier = confirm("verifier", deepcopy(request))
    if not isinstance(fa, dict) or not isinstance(verifier, dict) or fa != verifier:
        return None
    chosen = fa.get("choice_sha256")
    if not is_sha256(chosen) or chosen not in choices or fa != dict(proposal_sha256=proposal, choice_sha256=chosen):
        return None
    return choices[chosen], dict(method="dual_confirmation", proposal_sha256=proposal, choice_sha256=chosen, confirmations=_receipts(proposal, chosen))
