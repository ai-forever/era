"""Deterministic, opt-in query-v2 selection over an owner-admitted catalog.

No database, filesystem, clock, model or provider access. Inputs called facts
and capabilities MUST already be validated by the host service; worker claims
are deliberately not an input. A selected UNKNOWN card is diagnostic guidance
and never permission to execute a procedure.
"""

from __future__ import annotations

from collections.abc import Iterable
import copy
import hashlib
import unicodedata
from itertools import combinations

from era.core.card_contract import (
    POLICY_REVISION,
    READABLE,
    _dependencies as _dependencies,
    validate_delivery_card,
    NON_GATING,
    beacon_of,
    canonical_json,
    digest,
    evaluate,
    label,
    predicate,
    primitive,
    validate_card_contract,
)

SCORE_TYPE = "exact_address_coverage_count"
FA_SCORE_TYPE = "fa_semantic_coverage_count"


def _values(raw: object, name: str) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 512:
        raise ValueError("invalid_" + name)
    result = {}
    for key, value in raw.items():
        normalized = label(key)
        if normalized in result or not primitive(value):
            raise ValueError("invalid_" + name)
        result[normalized] = value
    return result


def _address(raw: object) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) - {"goal", "relation", "constraints", "state", "coverage"}:
        raise ValueError("invalid_query_address")
    out: dict = {}
    for key in ("goal", "relation"):
        if raw.get(key):
            out[key] = label(raw[key])
    constraints = raw.get("constraints", [])
    if not isinstance(constraints, list) or len(constraints) > 64:
        raise ValueError("invalid_query_constraints")
    out["constraints"] = sorted({label(x) for x in constraints})
    if raw.get("state") not in (None, "resolved", "unresolved", "ambiguous"):
        raise ValueError("invalid_address_state")
    # Keep the original implicit resolved key for both equivalent encodings.
    if raw.get("state") in ("unresolved", "ambiguous"):
        out["state"] = raw["state"]
    return out


def _address_relevance(card: dict, address: dict) -> dict:
    """The local backend can look up an explicit functional address only.

    Neither the question nor descriptive review metadata are an address.
    An unresolved label never grants a match, even when the fields coincide.
    """
    candidate = _address(beacon_of(card).get("address"))
    exact = bool(
        address.get("goal")
        and address.get("relation")
        and address.get("state", "resolved") == "resolved"
        and candidate.get("state", "resolved") == "resolved"
        and candidate.get("goal") == address["goal"]
        and candidate.get("relation") == address["relation"]
        and candidate.get("constraints", []) == address.get("constraints", [])
    )
    coverage = ["address:" + digest(candidate)[:16]] if exact else []
    return {
        "matched": exact,
        "via": "exact_functional_address",
        "matched_anchors": [],
        "coverage": coverage,
        "subquery_evidence": {},
        "score": len(coverage),
        "score_type": SCORE_TYPE,
    }


def _conditions(contract: dict, facts: dict, capabilities: dict, intent: dict, runtime_tools: dict | None = None) -> dict:
    checks, states, non_gating = [], [], []
    for condition in contract["conditions"]:
        category = condition["category"]
        if category in NON_GATING:
            non_gating.append(copy.deepcopy(condition))
            continue
        source = capabilities if category == "environment_capability" else intent if category == "task_intent" else facts
        state = evaluate(condition, source)
        if "runtime_tool" in condition:
            value = (runtime_tools if runtime_tools is not None else capabilities).get(condition["runtime_tool"])
            state = "UNKNOWN" if value is None else "TRUE" if value is True else "FALSE"
        states.append(state)
        checks.append(
            {
                "condition_id": condition["id"],
                "category": category,
                **predicate(condition),
                **({"runtime_tool": condition["runtime_tool"]} if "runtime_tool" in condition else {}),
                "state": state,
                "check": condition["check"],
            }
        )
    return {"state": "FALSE" if "FALSE" in states else "UNKNOWN" if "UNKNOWN" in states else "TRUE", "checks": checks, "non_gating": non_gating}


def _material(card: dict, contract: dict, applicability: dict, relevance: dict, *, dependency: bool = False) -> dict:
    body = card["body"]
    return {
        "id": card["id"],
        "version": card["version"],
        "title": card.get("title", ""),
        "body": body,
        "valid_until": card.get("valid_until"),
        "preconditions": card.get("preconditions", ""),
        "pre_json": copy.deepcopy(card.get("pre_json", [])),
        "beacon": beacon_of(card),
        "runtime_requires": copy.deepcopy(card.get("runtime_requires", [])),
        "query_contract": copy.deepcopy(contract["contract"]),
        "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "source_sha256": digest(card),
        "contract_sha256": digest({"review": contract["contract"], "conditions": contract["conditions"]}),
        "source": copy.deepcopy((contract["contract"] or {}).get("source", {"id": card["id"], "version": card["version"]})),
        "applicability": applicability["state"],
        "diagnostic_only": applicability["state"] != "TRUE",
        "required_checks": [copy.deepcopy(x) for x in applicability["checks"] if x["state"] != "TRUE"],
        "verified_checks": [copy.deepcopy(x) for x in applicability["checks"] if x["state"] == "TRUE"],
        "procedural_and_postconditions": copy.deepcopy(applicability["non_gating"]),
        "relevance": copy.deepcopy(relevance),
        "score": relevance["score"],
        "score_type": relevance["score_type"],
        "role": "dependency" if dependency else "answer",
        "policy_revision": POLICY_REVISION,
    }


def project_material(material: dict) -> dict:
    """Lossless instructional projection; full metadata stays in owner trace.

    Every body byte, source prerequisite, evaluated gating check (including
    TRUE), and procedural/postcondition survives. Only redundant machine
    metadata is replaced by its immutable source/contract/material hashes.
    """
    keys = (
        "id",
        "version",
        "title",
        "body",
        "preconditions",
        "body_sha256",
        "source_sha256",
        "contract_sha256",
        "source",
        "applicability",
        "diagnostic_only",
        "required_checks",
        "verified_checks",
        "procedural_and_postconditions",
        "role",
        "policy_revision",
    )
    out = {key: copy.deepcopy(material[key]) for key in keys if key in material}
    out["source_material_sha256"] = material["material_sha256"]
    out["coverage"] = copy.deepcopy(material["relevance"]["coverage"])
    out["coverage_scope"] = "matched_subquestions_only"
    out["material_sha256"] = digest(out)
    return out


def _witness(text: str, quote: object, limit: int) -> dict:
    """Pin one verbatim, unambiguous occurrence in the supplied Unicode text."""
    if not isinstance(quote, str) or not quote.strip() or len(quote) > limit:
        raise ValueError("invalid_semantic_quote")
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        raise ValueError("missing_or_ambiguous_semantic_quote")
    return {"start": start, "end": start + len(quote), "quote": quote}


def _word_part(char: str) -> bool:
    return char.isalnum() or unicodedata.category(char).startswith("M") or char == "_"


_SIGNS = "+-−＋－"
_CONNECTORS = "-‐‑._/:"


def _splits_value(text: str, offset: int) -> bool:
    """Reject clipping a signed number, a decimal, or a joined identifier at either edge."""
    for pos in (offset - 1, offset):
        if not 0 <= pos < len(text) - 1:
            continue
        left, ch, right = text[pos - 1] if pos else "", text[pos], text[pos + 1]
        if pos == offset - 1 and ch in _SIGNS and right.isdecimal():
            return True
        if left and ch in _CONNECTORS and _word_part(left) and _word_part(right) and (left.isdecimal() or right.isdecimal()):
            return True
        if ch in ",٫" and left.isdecimal() and right.isdecimal():
            return True
    return False


def _substantive(text: str, mark: dict) -> bool:
    """Check witness boundaries, without stemming or using a task vocabulary."""
    i, end = mark["start"], mark["end"]
    if _splits_value(text, i) or _splits_value(text, end):
        return False
    while i < end:
        if not _word_part(text[i]):
            i += 1
            continue
        start = i
        while i < end and _word_part(text[i]):
            i += 1
        token = text[start:i]
        if len(token) > 1 and all(unicodedata.category(c) == "Lo" and unicodedata.east_asian_width(c) in {"W", "F"} for c in token):
            return True
        if (start == 0 or not _word_part(text[start - 1])) and (i == len(text) or not _word_part(text[i])):
            if (
                len(token) == 1
                and token.islower()
                and text.strip() != token
                and not any(text[max(0, start - 1) : i + 1] == left + token + right for left, right in _DELIMITERS)
            ):
                continue
            if any(char.isalnum() for char in token):
                return True
    return False


_DELIMITERS = (("`", "`"), ('"', '"'), ("'", "'"), ("«", "»"), ("“", "”"), ("‘", "’"), ("„", "“"), ("「", "」"), ("『", "』"))


def _quoted_symbols(text: str) -> set[str]:
    symbols = set()
    for left, right in _DELIMITERS:
        start = text.find(left)
        while start >= 0:
            end = text.find(right, start + 1)
            if end < 0:
                break
            candidate = text[start + 1 : end]
            if candidate and not any(c.isalnum() for c in candidate) and any(unicodedata.category(c)[0] in "PS" for c in candidate):
                symbols.add(candidate)
            start = text.find(left, end + 1)
    return symbols


def _literal_match(text: str, mark: dict, symbol: str) -> bool:
    """Only explicit data inside this exact occurrence can support a symbol claim."""
    if not symbol or any(c.isalnum() for c in symbol) or not any(unicodedata.category(c)[0] in "PS" for c in symbol):
        return False
    if text.strip() == symbol == mark["quote"].strip():
        return True
    for left, right in _DELIMITERS:
        if left + symbol + right in mark["quote"]:
            return True
        if mark["quote"] == symbol and text[max(0, mark["start"] - 1) : mark["end"] + 1] == left + symbol + right:
            return True
    return False


def _literal_value(mark: dict) -> str:
    value = mark["quote"].strip()
    for left, right in _DELIMITERS:
        if value.startswith(left) and value.endswith(right) and len(value) > 2:
            return value[1:-1]
    return value


def _value_only(mark: dict) -> str | None:
    """A bare numeric or ID witness offers no explanatory context beyond that exact value."""
    value = _literal_value(mark)
    if not any(c.isdecimal() for c in value) or not all(_word_part(c) or c in _SIGNS + _CONNECTORS + ",٫" for c in value):
        return None
    return value.replace("−", "-").replace("－", "-").replace("＋", "+")


def _supported(question: str, body: str, evidence: dict) -> bool:
    """The same explicit literal can support a symbol question, never an incidental punctuation mark."""
    body_mark = evidence["body"]
    body_has_word = _substantive(body, body_mark)
    body_symbols = _quoted_symbols(body_mark["quote"])
    body_value = _value_only(body_mark)
    for item in evidence["question"]:
        if body_has_word and _substantive(question, item):
            symbols = _quoted_symbols(item["quote"])
            if body_symbols and symbols and body_symbols.isdisjoint(symbols):
                return False
            value = _value_only(item)
            if value and body_value and value != body_value:
                return False
            continue
        symbol = _literal_value(item if body_has_word else body_mark)
        if not (_literal_match(question, item, symbol) and _literal_match(body, body_mark, symbol)):
            return False
    return True


def validate_semantic_reading(raw: object, cards: list[dict] | tuple[dict, ...], question: str) -> dict:
    """Validate one owner-only reading against the unmodified query and card bytes."""
    if not isinstance(raw, dict) or len(raw) > len(cards):
        raise ValueError("invalid_semantic_selection")
    by_id = {card["id"]: card for card in cards}
    out = {}
    for aid, row in raw.items():
        if aid not in by_id:
            raise ValueError("semantic_selection_unknown_id")
        if not isinstance(row, dict) or set(row) != {"version", "body_sha256", "coverage", "body_quote", "reason"}:
            raise ValueError("invalid_semantic_selection")
        card = by_id[aid]
        if type(row["version"]) is not int or row["version"] != card.get("version"):
            raise ValueError("semantic_selection_wrong_version")
        if not isinstance(card.get("body"), str) or row["body_sha256"] != hashlib.sha256(card["body"].encode("utf-8")).hexdigest():
            raise ValueError("semantic_selection_wrong_body_hash")
        coverage = row["coverage"]
        if (
            not isinstance(coverage, list)
            or not 1 <= len(coverage) <= 64
            or any(not isinstance(unit, str) for unit in coverage)
            or len(set(coverage)) != len(coverage)
        ):
            raise ValueError("invalid_semantic_selection_coverage")
        if not isinstance(row["reason"], str) or not row["reason"].strip() or len(row["reason"]) > 2000:
            raise ValueError("invalid_semantic_selection_reason")
        evidence = {
            "question": [_witness(question, unit, 500) for unit in sorted(coverage)],
            "body": _witness(card["body"], row["body_quote"], 2000),
        }
        out[aid] = {
            "matched": _supported(question, card["body"], evidence),
            "via": "fa_semantic_selection",
            "matched_anchors": [],
            "coverage": sorted(set(coverage)),
            "reason": row["reason"],
            "subquery_evidence": evidence,
            "score": len(coverage),
            "score_type": FA_SCORE_TYPE,
        }
    return out


def _semantic_selection(raw: object, cards: list[dict] | tuple[dict, ...], question: str) -> tuple[dict, str | None]:
    """Require independent source-bound readings. Never compare free-form reasons."""
    if not isinstance(raw, tuple) or len(raw) != 2:
        raise ValueError("two_semantic_readings_required")
    fa, verifier = (validate_semantic_reading(reading, cards, question) for reading in raw)
    # A disputed root might be another root's dependency. Withhold the
    # whole bundle to avoid admitting the disputed card through that path.
    if fa.keys() != verifier.keys() or any(row["subquery_evidence"] != verifier[aid]["subquery_evidence"] for aid, row in fa.items()):
        return {}, "independent_readings_disagree"
    if any(not row["matched"] for row in fa.values()):
        return {}, "insufficient_semantic_evidence"
    return fa, None


def estimate_tokens(value: object) -> int:
    """Estimate tokens as the ceiling of canonical UTF-8 bytes divided by four."""
    return (len(canonical_json(value).encode("utf-8")) + 3) // 4


def missing_by_category(checks: Iterable[dict]) -> dict[str, list[str]]:
    """Split unresolved checks into missing facts, capabilities and task intent."""
    checks = list(checks)
    return {
        "missing_facts": sorted({c["fact"] for c in checks if c.get("category") not in {"environment_capability", "task_intent"}}),
        "missing_capabilities": sorted({c["fact"] for c in checks if c.get("category") == "environment_capability"}),
        "missing_intent": sorted({c["fact"] for c in checks if c.get("category") == "task_intent"}),
    }


def _sealed(material: dict) -> dict:
    """Replace the material's own hash with the digest of its current content."""
    material.pop("material_sha256", None)
    material["material_sha256"] = digest(material)
    return material


def _prepared_material(row: dict, dependency: bool, checks: list[dict] | None) -> dict:
    material = _material(row["card"], row["contract"], row["evaluation"], row["relevance"], dependency=dependency)
    if checks:
        material.update(applicability="UNKNOWN", diagnostic_only=True, required_checks=copy.deepcopy(checks))
    return _sealed(material)


def select_query(
    cards: list[dict] | tuple[dict, ...],
    question: str,
    intent: dict | None = None,
    facts: dict | None = None,
    capabilities: dict[str, bool | None] | list[str] | tuple[str, ...] | None = None,
    address: dict | None = None,
    budget: int | dict | None = 1200,
    *,
    semantic_selection: tuple[dict, dict] | None = None,
) -> dict:
    """Select a dependency-complete, conflict-free, bounded diagnostic response.

    `budget` is max estimated JSON tokens, {max_tokens, max_materials}, or None
    for unbounded delivery. Estimates use UTF-8 JSON bytes / 4 (ceiling).
    `semantic_selection` takes the owner's independent FA and verifier readings.
    Without them, only a complete structured functional address can match.
    No text interpretation can substitute for a host-attested prerequisite.
    Catalog admission/provenance/validity must be performed by the host. Explicit
    negative or missing declared admission flags fail closed here as defense in
    depth. Input order cannot affect output.
    """
    if not isinstance(question, str) or not question.strip() or len(question) > 32000:
        raise ValueError("query_requires_explicit_question")
    if not isinstance(cards, (list, tuple)) or len(cards) > 8192:
        raise ValueError("invalid_query_catalog")
    facts, intent = _values(facts, "query_facts"), _values(intent, "query_intent")
    if isinstance(capabilities, (list, tuple)):
        capabilities = {x: True for x in capabilities}
    runtime_tools = {} if capabilities is None else capabilities
    if not isinstance(runtime_tools, dict) or len(runtime_tools) > 512:
        raise ValueError("invalid_query_capabilities")
    capabilities = {}
    for key, value in runtime_tools.items():
        normalized = label(key)
        if value is not None and type(value) is not bool:
            raise ValueError("capabilities_require_boolean_attestation")
        capabilities[normalized] = value if normalized not in capabilities or capabilities[normalized] is value else None
    if any(type(x) is not bool and x is not None for x in capabilities.values()):
        raise ValueError("capabilities_require_boolean_attestation")
    address = _address(address)
    if budget is None:
        max_tokens, max_materials = None, None
    elif type(budget) is int:
        max_tokens, max_materials = budget, 16
    elif isinstance(budget, dict) and not set(budget) - {"max_tokens", "max_materials"}:
        max_tokens, max_materials = budget.get("max_tokens", 1200), budget.get("max_materials", 16)
    else:
        raise ValueError("invalid_query_budget")
    if budget is not None and (type(max_tokens) is not int or not 0 <= max_tokens <= 100000 or type(max_materials) is not int or not 0 <= max_materials <= 128):
        raise ValueError("invalid_query_budget")
    prepared: dict[str, dict] = {}
    rejected, applicability = {}, {}
    stages = {
        "input": len(cards),
        "eligible": 0,
        "contract_valid": 0,
        "relevant": 0,
        "applicability_true": 0,
        "applicability_unknown": 0,
        "applicability_false": 0,
        "after_applicability": 0,
        "after_relations": 0,
        "after_conflicts": 0,
        "dependency_complete": 0,
        "after_coverage": 0,
        "after_budget": 0,
        "selected_materials": 0,
    }
    seen = set()
    for card in cards:
        if not isinstance(card, dict) or not isinstance(card.get("id"), str) or not card["id"].strip():
            raise ValueError("catalog_card_requires_identity")
        if card["id"] in seen:
            raise ValueError("duplicate_catalog_card_id")
        seen.add(card["id"])
    semantic, issue = _semantic_selection(semantic_selection, cards, question) if semantic_selection is not None else (None, None)
    for card in sorted(cards, key=lambda x: x["id"]):
        aid = card["id"]
        reasons = []
        if (
            card.get("retired", False)
            or card.get("status", "accepted") not in READABLE
            or card.get("accepted", True) is not True
            or "status" not in card
            and card.get("accepted") is not True
        ):
            reasons.append("not_accepted_or_retired")
        for flag in ("provenance_valid", "rights_valid", "cohort_valid", "validity_valid", "source_valid", "eligible"):
            if flag in card and card[flag] is not True:
                reasons.append(flag + "_not_true")
        if (card.get("valid_from") is not None or card.get("valid_until") is not None) and card.get("validity_valid") is not True:
            reasons.append("validity_not_attested")
        if type(card.get("version")) is not int or card.get("version", 0) < 1 or not isinstance(card.get("body"), str):
            reasons.append("invalid_material_version_or_body")
        if reasons:
            rejected[aid] = reasons
            continue
        stages["eligible"] += 1
        try:
            contract = validate_card_contract(card)
            if contract["review_required"]:
                rejected[aid] = list(contract["warnings"])
                continue
            relation = (
                _address_relevance(card, address)
                if semantic is None
                else semantic.get(
                    aid,
                    {
                        "matched": False,
                        "via": "fa_semantic_selection",
                        "matched_anchors": [],
                        "coverage": [],
                        "subquery_evidence": {},
                        "score": 0,
                        "score_type": FA_SCORE_TYPE,
                    },
                )
            )
            dependencies, conflicts = validate_delivery_card(card)
            evaluation = _conditions(contract, facts, capabilities, intent, runtime_tools)
        except (ValueError, TypeError, KeyError) as exc:
            rejected[aid] = ["invalid_card_contract:" + str(exc)]
            continue
        stages["contract_valid"] += 1
        prepared[aid] = {
            "card": card,
            "contract": contract,
            "relevance": relation,
            "evaluation": evaluation,
            "dependencies": dependencies,
            "conflicts": conflicts,
        }
        if not relation["matched"]:
            rejected[aid] = ["no_exact_functional_address" if semantic is None else issue or "not_selected_by_readers"]
            continue
        stages["relevant"] += 1
        applicability[aid] = evaluation["state"]
        stages["applicability_" + evaluation["state"].lower()] += 1
        if evaluation["state"] == "FALSE":
            rejected[aid] = ["genuine_false_precondition"]
        else:
            stages["after_applicability"] += 1
    # Dependency-only nodes need not independently match the question, but must
    # pass the same acceptance, contract, applicability and relation safeguards.
    available = {aid for aid, row in prepared.items() if row["evaluation"]["state"] != "FALSE"}
    for aid in sorted(available.copy()):
        if prepared[aid]["card"].get("relation_blocked") is True:
            available.remove(aid)
            rejected[aid] = ["blocked_by_accepted_relation"]
    roots = {aid for aid in available if prepared[aid]["relevance"]["matched"]}
    if address.get("state") == "ambiguous":
        for aid in roots:
            rejected[aid] = ["ambiguous_address_requires_clarification"]
        roots = set()
    stages["after_relations"] = len(roots)
    # Unresolved accepted conflicts block both ends rather than choose by weight.
    conflict_blocked = {aid for aid in available if any(other in available for other in prepared[aid]["conflicts"])}
    conflict_blocked |= {other for aid in available for other in prepared[aid]["conflicts"] if other in available}
    for aid in conflict_blocked:
        rejected[aid] = ["unresolved_conflict"]
    available -= conflict_blocked
    roots &= available
    stages["after_conflicts"] = len(roots)
    closures: dict[str, set[str]] = {}
    dependency_checks: dict[str, list[dict]] = {}
    for root in sorted(roots):
        visiting: set[str] = set()
        done: set[str] = set()

        def visit(aid: str, version: int) -> None:
            if aid in visiting:
                raise ValueError("dependency_cycle")
            if len(visiting) >= 128:
                raise ValueError("dependency_depth_exceeded")
            if aid not in available or prepared[aid]["card"]["version"] != version:
                raise ValueError("dependency_unavailable_or_wrong_version")
            if aid in done:
                return
            visiting.add(aid)
            checks = [{"material_id": aid, **copy.deepcopy(check)} for check in prepared[aid]["evaluation"]["checks"] if check["state"] == "UNKNOWN"]
            for dep in prepared[aid]["dependencies"]:
                if "satisfied_by" in dep and evaluate(dep["satisfied_by"], facts) == "TRUE":
                    continue
                visit(dep["artifact_id"], dep["version"])
                checks.extend(dependency_checks[dep["artifact_id"]])
            visiting.remove(aid)
            done.add(aid)
            dependency_checks[aid] = list({canonical_json(check): check for check in checks}.values())

        try:
            visit(root, prepared[root]["card"]["version"])
            closures[root] = done
            if any(prepared[x]["evaluation"]["state"] == "UNKNOWN" for x in done):
                applicability[root] = "UNKNOWN"
        except ValueError as exc:
            rejected[root] = [str(exc)]
    stages["dependency_complete"] = len(closures)
    selected: set[str] = set()
    selected_roots: set[str] = set()
    covered: set[str] = set()
    materials: dict[str, dict] = {}
    candidate_materials, delivery_bundles = {}, []
    for root in sorted(closures, key=lambda aid: (-prepared[aid]["relevance"]["score"], aid)):
        for aid in sorted(closures[root]):
            if aid in candidate_materials:
                continue
            candidate_materials[aid] = _prepared_material(prepared[aid], True, dependency_checks.get(aid))
        delivery_bundles.append({"root": root, "members": sorted(closures[root]), "coverage": prepared[root]["relevance"]["coverage"]})
    preferred = set()
    if semantic is None and len(closures) <= 10 and len(candidate_materials) <= 128:
        # Count shared prerequisites once. Bound the exact search by the
        # number of root choices rather than the number of dependencies.
        dependencies_costs = {aid: estimate_tokens(project_material(value)) for aid, value in candidate_materials.items()}
        costs = {}
        for aid in closures:
            material = _sealed(dict(candidate_materials[aid], role="answer"))
            costs[aid] = estimate_tokens(project_material(material))
        best = (0, 0, 0, 0)
        for size in range(1, min(max_materials if max_materials is not None else len(closures), len(closures)) + 1):
            for group in combinations(sorted(closures), size):
                members = {member for root in group for member in closures[root]}
                if max_materials is not None and len(members) > max_materials:
                    continue
                cost = sum(costs[i] if i in group else dependencies_costs[i] for i in members)
                if max_tokens is not None and cost > max_tokens:
                    continue
                units = set().union(*(prepared[i]["relevance"]["coverage"] for i in group))
                uncertain = sum(prepared[i]["evaluation"]["state"] != "TRUE" for i in members)
                score = (len(units), -uncertain, -size, -cost)
                if score > best:
                    best, preferred = score, set(group)
    spent = 0
    pending = set(closures)
    while pending:
        # Recompute marginal coverage after each addition; weights are not
        # relevance evidence and never appear as retrieval scores.
        ordered = sorted(
            pending,
            key=lambda aid: (
                aid not in preferred,
                -len(set(prepared[aid]["relevance"]["coverage"]) - covered),
                bool(dependency_checks.get(aid)) or prepared[aid]["evaluation"]["state"] != "TRUE",
                aid,
            ),
        )
        root = ordered[0]
        pending.remove(root)
        marginal_coverage = set(prepared[root]["relevance"]["coverage"]) - covered
        if not marginal_coverage and semantic is None:
            rejected[root] = ["no_incremental_coverage"]
            continue
        stages["after_coverage"] += 1
        additions = closures[root] - selected
        batch = {}
        for aid in sorted(additions):
            batch[aid] = _prepared_material(prepared[aid], aid != root, dependency_checks.get(aid))
        if root in materials and materials[root]["role"] != "answer":
            batch[root] = _sealed({**copy.deepcopy(materials[root]), "role": "answer"})

        def estimate(material: dict) -> int:
            return estimate_tokens(project_material(material))

        cost = sum(estimate(item) - (estimate(materials[aid]) if aid in materials else 0) for aid, item in batch.items())
        if max_tokens is not None and spent + cost > max_tokens or max_materials is not None and len(selected | additions) > max_materials:
            rejected[root] = ["response_budget_exhausted"]
            continue
        spent += cost
        selected |= additions
        selected_roots.add(root)
        covered |= marginal_coverage
        materials.update(batch)
        stages["after_budget"] += 1
    # Return diagnostics only for actually relevant candidates; unrelated cards
    # cannot manufacture missing-fact clarification or reveal their conditions.
    checks = [copy.deepcopy(check) for aid in sorted(selected_roots) for check in dependency_checks.get(aid, [])]
    checks = list({canonical_json(check): check for check in checks}.values())
    if materials:
        conditional = any(x["diagnostic_only"] for x in materials.values())
        status, outcome = ("conditional", "missing_evidence") if conditional else ("ready", "applicable_knowledge")
    elif not cards:
        status, outcome = "abstain", "no_knowledge"
    elif issue:
        status = "needs_clarification" if issue == "independent_readings_disagree" else "abstain"
        outcome = issue
    elif address.get("state") == "ambiguous":
        status, outcome = "needs_clarification", "ambiguous_address"
    elif stages["relevant"] and stages["applicability_false"] == stages["relevant"]:
        status, outcome = "abstain", "genuine_false"
    elif any("response_budget_exhausted" in reasons for reasons in rejected.values()):
        status, outcome = "abstain", "budget_exhausted"
    elif stages["relevant"]:
        status, outcome = "abstain", "no_applicable_knowledge"
    elif semantic is None or address.get("state") == "unresolved" or address.get("goal"):
        status, outcome = "abstain", "unresolved_address"
    else:
        status, outcome = "abstain", "no_relevant_knowledge"
    stages["selected_materials"] = len(materials)
    expected_coverage = {c for row in prepared.values() if row["relevance"]["matched"] for c in row["relevance"]["coverage"]}
    return {
        "schema": "era-query-selection-v2",
        "status": status,
        "outcome": outcome,
        "materials": [materials[x] for x in sorted(materials)],
        "applicability": applicability,
        **missing_by_category(checks),
        "required_checks": checks,
        "coverage": sorted(covered),
        "coverage_gaps": sorted(expected_coverage - covered),
        "coverage_scope": "matched_subquestions_only",
        "candidate_materials": candidate_materials,
        "delivery_bundles": delivery_bundles,
        "stage_counts": stages,
        "rejections": {aid: reasons for aid, reasons in sorted(rejected.items()) if aid not in selected},
        "root_rejections": dict(sorted(rejected.items())),
        "query_hash": hashlib.sha256(question.encode("utf-8")).hexdigest(),
        "query_provenance": "explicit_worker_question",
        "policy_revision": POLICY_REVISION,
        "score_type": SCORE_TYPE if semantic is None else FA_SCORE_TYPE,
        "selection_mode": "exact_address" if semantic is None else "fa_semantic",
        "catalog_sha256": digest(sorted(cards, key=lambda x: x["id"])),
        "budget": {
            "max_tokens": max_tokens,
            "max_materials": max_materials,
            "estimated_tokens": spent,
            "estimate_type": "projected_material_utf8_bytes_div_4_ceiling",
        },
        "calibrated_probability": None,
        "delivery_confirmed": False,
        "application_confirmed": False,
    }
