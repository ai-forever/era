"""Deterministic resolution of a situation to functional addresses and the guidance that follows."""

from __future__ import annotations
from collections import defaultdict
import hashlib
import json
from ..core.channel_keys import PREFIX, literal_address

from . import address_search as search
from .address_search import functional_label
from .beacon import _address_key, _choice_id, evaluate_condition


def resolve_address(situation: dict, metadata: dict[str, dict]) -> dict:
    """Match platform-encoded functional labels, never product/title similarity.

    A numeric score is explicitly a rule-based match score, not probability.
    Additional constraints distinguish otherwise similar situations.
    """
    if not search.applies(situation) or search.current_mode() == "legacy":
        return _resolve(situation, metadata, False)
    fresh = _resolve(situation, metadata, True)
    if search.current_mode() == "shadow":
        old = _resolve(situation, metadata, False)
        search.observe(situation, old, fresh)
        return old
    return fresh


def _resolve(situation: dict, metadata: dict[str, dict], upgraded: bool) -> dict:
    referenced = situation.get("encoding_evidence", {}).get("schema") in ("beacon-situation-encoding-v3", "beacon-situation-encoding-v4")
    goal, relation = situation["goal"], situation["relation"]
    if upgraded:
        goal, relation = search.coordinates(goal, relation)
    elif referenced:
        goal, relation = functional_label(goal), functional_label(relation)
    constraints = set(situation["constraints"])
    grouped = defaultdict(list)
    for aid, meta in metadata.items():
        grouped[_address_key(meta["address"])].append(aid)
    alternatives: list[dict] = []
    exact: list[dict] = []
    broad: list[dict] = []
    legacy: list[dict] = []
    literal = literal_address(situation)
    equivalents = search.source_sentence_equivalents(situation) if upgraded else {}
    sentence_keys: set[str] = set()
    # A separately reviewed paraphrase must pass the original arbitration path.
    may_propose = upgraded and not situation.get("encoding_evidence", {}).get("review", {}).get("alignment")
    proposal = search.proposal_key(goal, relation) if may_propose else None
    weak_terms = search.related_terms(goal, relation) if may_propose else set()
    review_required = False
    proposed: list[dict] = []
    for key, ids in sorted(grouped.items()):
        address = json.loads(key)
        pair = (address["goal"], address["relation"])
        if upgraded:
            pair = search.published_pair(*pair)
        elif referenced:
            pair = (functional_label(pair[0]), functional_label(pair[1]))
        if not goal or not relation or pair[1] != relation:
            continue
        if pair[0] != goal:
            if proposal and proposal == search.proposal_key(*pair) and constraints.issubset(address["constraints"]):
                # Retain the signed address. Even a single candidate needs an
                # explicit route selection and the normal eligibility checks.
                proposed.append({"address": address, "artifact_ids": sorted(ids), "missing_constraints": sorted(set(address["constraints"]) - constraints)})
            elif weak_terms and len(weak_terms & search.related_terms(*pair)) >= 2:
                review_required = True
            continue
        stored = set(address["constraints"])
        if equivalents and search.source_sentence_match(equivalents, constraints, stored, [metadata[x] for x in ids]):
            sentence_keys.add(_choice_id(address))
        sentence_match = bool(sentence_keys) and _choice_id(address) in sentence_keys
        missing = [] if sentence_match else sorted(stored - constraints)
        item = {"address": address, "artifact_ids": sorted(ids), "missing_constraints": missing}
        alternatives.append(item)
        if literal is not None and set(address["constraints"]) == literal:
            legacy.append({**item, "missing_constraints": []})
        if not missing:
            (exact if stored == constraints or sentence_match else broad).append(item)
    needs_selection = not alternatives and bool(proposed)
    if needs_selection:
        # Never choose a top-k winner or discard an unseen alternative silently.
        if len(proposed) <= 8:
            alternatives = proposed
        else:
            review_required = True
    choice = situation.get("selected_address")
    strict = situation.get("encoding_evidence", {}).get("schema") == "beacon-situation-encoding-v4"
    compatible = (
        [a for a in alternatives if constraints.issubset(a["address"]["constraints"]) or _choice_id(a["address"]) in sentence_keys] if strict else alternatives
    )
    if sentence_keys and len(exact) > 1:
        # Never break a collision by an apparently different punctuation mark.
        compatible = []
    if not exact and strict:
        exact = legacy
    chosen = [a for a in compatible if _choice_id(a["address"]) == choice] if choice else exact or ([] if strict else broad)
    unknown = situation.get("unresolved_discriminators", [])
    if choice and not chosen:
        state, ids = "unresolved", []
    elif unknown and alternatives and not choice:
        state, ids = "ambiguous", []
    elif len(chosen) == 1:
        state, ids = "resolved", chosen[0]["artifact_ids"]
    elif len(chosen) > 1 or alternatives:
        state, ids = "ambiguous", []
    else:
        state, ids = "unresolved", []
    result = {
        "state": state,
        "artifact_ids": ids,
        "alternatives": alternatives,
        "missing_distinguishers": sorted({x for a in alternatives for x in a["missing_constraints"]}),
        "score": 1.0 if state == "resolved" and chosen[0] in exact else 0.5 if state == "resolved" else 0.0,
        "score_kind": "deterministic_match_not_probability",
        "calibrated": False,
        "basis": "functional_address_v1",
        "coverage_established": False,
    }
    if upgraded:
        result["basis"] = search.VERSION
        if needs_selection and alternatives:
            result["selection_required"] = True
        if review_required and not alternatives:
            result["scope_review_required"] = True
    if unknown:
        result["unresolved_discriminators"] = json.loads(json.dumps(unknown))
    if strict and not ids and alternatives and constraints and not choice:
        typed = any(x.startswith(PREFIX) for x in constraints)
        other = [a["address"]["constraints"] for a in alternatives if a["address"]["constraints"]]
        if other and all(any(x.startswith(PREFIX) for x in terms) != typed for terms in other):
            result["address_upgrade"] = {
                "target": "memory" if typed else "query",
                "reason": "different_address_encodings",
                "next_step": "Review legacy channel addresses with the owner before upgrading."
                if typed
                else "Request a fresh reading with channel and mode on the action.",
            }
    if strict:
        result["compatible_choices"] = [_choice_id(a["address"]) for a in compatible]
    return result


def _missing_only(issues: list[dict] | None) -> bool:
    return (
        issues is not None
        and bool(issues)
        and all(
            check.get("reason") == "semantic_precondition" and check.get("detail") == "missing_fact" and check.get("state") == "unknown" for check in issues
        )
    )


_DECLINE = hashlib.sha256(b"decline-address-clarification").hexdigest()


def _confirmed_alternative(situation: dict, answer: dict, metadata: dict) -> dict:
    """Only try the other complete confirmed wording after a strict miss, inside the owner."""
    if answer["state"] != "unresolved" or answer["alternatives"] or situation.get("selected_address") or situation.get("route_choices"):
        return answer
    proof = situation.get("encoding_evidence", {})
    if proof.get("schema") != "beacon-situation-encoding-v4":
        return answer
    receipt = proof.get("review", {}).get("alignment", {})
    if receipt.get("method") != "dual_paraphrase":
        return answer
    from ..core.instruction_review import validate_review

    validate_review(situation)
    alternative = receipt["options"][1]
    matches = resolve_address({**situation, **alternative}, metadata)
    if matches["state"] != "resolved" or matches["score"] != 1.0 or len(matches["alternatives"]) != 1:
        return answer
    return matches


def _task_addresses(situation: dict, metadata: dict[str, dict]) -> tuple[dict, list[dict]]:
    """Resolve each grounded intent independently, then share one eligibility/ranking/budget pass."""
    intents = [situation]
    known = {(situation["goal"], situation["relation"], tuple(situation["constraints"]))}
    for part in situation.get("subquestions", []):
        key = (part["goal"], part["relation"], tuple(part["constraints"]))
        if key not in known:
            intents.append({**situation, **part})
            known.add(key)
    answers = []
    preview_ids = set()
    choice = situation.get("selected_address")
    for index, intent in enumerate(intents):
        ordinary = {k: v for k, v in intent.items() if k != "selected_address"}
        answer = resolve_address(ordinary, metadata)
        if index == 0:
            answer = _confirmed_alternative(situation, answer, metadata)
        route_id = _choice_id({k: intent[k] for k in ("goal", "relation", "constraints")})
        selected = situation.get("route_choices", {}).get(route_id)
        if not situation.get("route_choices") and (
            any(_choice_id(a["address"]) == choice for a in answer["alternatives"]) or index == 0 and choice == _DECLINE
        ):
            selected = choice
        if answer["state"] == "ambiguous" and selected:
            answer = resolve_address({**ordinary, "selected_address": selected}, metadata)
            if answer["state"] == "resolved":
                preview_ids.update(answer["artifact_ids"])
        if answer["state"] == "resolved" and answer["score"] == 1.0:
            preview_ids.update(answer["artifact_ids"])
        answer["route_id"] = route_id
        if "source_quote" in intent:
            answer["source_quote"] = intent["source_quote"]
        answers.append(answer)
    found = [a for a in answers if a["state"] == "resolved"]
    ambiguous = [a for a in answers if a["state"] == "ambiguous"]
    merged = dict((found or ambiguous or answers)[0])
    merged["artifact_ids"] = sorted({aid for a in found for aid in a["artifact_ids"]})
    # Only an exact or explicitly chosen route may produce a conditional preview.
    merged["preview_ids"] = sorted(preview_ids)
    return merged, answers


def _worker_guidance(
    resolution: dict,
    situation: dict,
    rows: dict[str, dict],
    metadata: dict[str, dict],
    reasons: dict[str, list[dict]],
    links: list[dict],
    *,
    items_left: int,
    tokens_left: int,
) -> dict:
    """Show checks and intent choices for eligible material. A preview is never a borrow of its body."""
    guidance: dict = {"conditional_previews": [], "clarification": None}
    available = {aid for aid in metadata if not reasons.get(aid) or _missing_only(reasons[aid])}
    conflicting = {
        aid
        for edge in links
        if edge["rel"] in {"conflicts", "incompatible", "unresolved_conflict"} and edge["src"] in available and edge["dst"] in available
        for aid in (edge["src"], edge["dst"])
    }

    def eligible(root: str) -> bool:
        pending, seen = [root], set()
        while pending:
            aid = pending.pop()
            if aid in seen:
                continue
            if aid not in available or aid in conflicting or (aid != root and reasons.get(aid)):
                return False
            seen.add(aid)
            for dep in metadata[aid]["dependencies"]:
                if "satisfied_by" in dep and evaluate_condition(dep["satisfied_by"], situation["facts"])["state"] == "true":
                    continue
                target = dep["artifact_id"]
                if target not in rows or rows[target]["version"] != dep["version"]:
                    return False
                pending.append(target)
        return True

    def fits(value: dict) -> int:
        # UTF-8 byte size is a conservative upper bound for text-token budgeting.
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    if not items_left or tokens_left <= 0:
        return guidance
    if resolution["state"] == "ambiguous":
        choices = []
        for alternative in resolution["alternatives"]:
            if "compatible_choices" in resolution and _choice_id(alternative["address"]) not in resolution["compatible_choices"]:
                continue
            cards = [aid for aid in alternative["artifact_ids"] if eligible(aid)]
            if cards:
                # Describe the actual source-bound materials, not just abstract labels.
                scope = [{"title": rows[aid]["title"], "required_conditions": [c["fact"] for c in metadata[aid]["pre"]]} for aid in cards]
                choices.append({"choice_id": _choice_id(alternative["address"]), "constraints": alternative["address"]["constraints"], "scope": scope})
        if not choices:
            return guidance
        # The same public method labels must not become an arbitrary tie break
        # when separate addresses converge on one normalized key.
        if resolution.get("basis") == search.VERSION and len({frozenset(c["constraints"]) for c in choices}) < len(choices):
            guidance["scope_review_required"] = True
            return guidance
        groups = [set(c["constraints"]) for c in choices]
        varying = set.union(*groups) - set.intersection(*groups)
        missing = set.union(*groups) - set(situation["constraints"])
        labels = sorted(varying or missing or {d["feature"] for d in situation.get("unresolved_discriminators", [])})
        discriminator = labels[0] if labels else ""
        question = (
            "Which option applies to your task given the condition “" + discriminator + "”?"
            if discriminator
            else "Which of these conditions describe your task?"
        )
        if len(choices) == 1:
            question = "Does the scope of “" + choices[0]["scope"][0]["title"] + "” apply to your task?"
        prompt = {
            "question": question,
            "discriminator": discriminator,
            "choices": choices,
            "route_id": resolution.get("route_id"),
            "decline_choice_id": _DECLINE,
            "decline_label": "None apply",
        }
        if fits(prompt) + 100 <= tokens_left:
            guidance["clarification"] = prompt
        return guidance
    if resolution["state"] != "resolved":
        return guidance
    preview_ids = resolution.get("preview_ids", resolution["artifact_ids"] if (resolution["score"] == 1.0 or situation.get("selected_address")) else [])
    for aid in preview_ids:
        if not _missing_only(reasons.get(aid)) or not eligible(aid):
            continue
        checks = [c for c in metadata[aid]["pre"] if evaluate_condition(c, situation["facts"])["state"] == "unknown"]
        preview = {
            "artifact_id": aid,
            "version": rows[aid]["version"],
            "title": rows[aid]["title"],
            "diagnostic_only": True,
            "required_checks": checks,
            "question": "Check the source for each applicability condition in required_checks.",
        }
        cost = fits(preview)
        if cost <= tokens_left:
            guidance["conditional_previews"].append(preview)
            tokens_left -= cost
            if len(guidance["conditional_previews"]) == items_left:
                break
    return guidance


def resolution_metrics(cases: list[dict]) -> dict:
    """Qualification counts from independently labelled cases, not task grades.

    The evaluator supplies `correct` for resolved outputs. Abstention cannot
    improve coverage or become a successful address. Thresholds belong to the
    preregistered qualification policy; these descriptive metrics invent none.
    """
    if not isinstance(cases, list) or not cases:
        raise ValueError("labelled_resolution_cases_required")
    counts = {state: 0 for state in ("resolved", "ambiguous", "fallback", "unresolved")}
    correct = 0
    for item in cases:
        if not isinstance(item, dict) or item.get("state") not in counts:
            raise ValueError("invalid_resolution_case")
        state = item["state"]
        counts[state] += 1
        if state == "resolved":
            if type(item.get("correct")) is not bool:
                raise ValueError("resolved_case_requires_independent_label")
            correct += int(item["correct"])
    return {
        "n": len(cases),
        "counts": counts,
        "resolved_coverage": counts["resolved"] / len(cases),
        "accuracy_among_resolved": correct / counts["resolved"] if counts["resolved"] else None,
        "incorrect_resolutions": counts["resolved"] - correct,
        "correctly_resolved_fraction": correct / len(cases),
        "abstention_is_success": False,
    }
