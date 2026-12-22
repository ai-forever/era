"""Owner-side delivery view. The catalog, original reply and two readings remain intact."""

from __future__ import annotations

import hashlib
import re

from era.core.card_contract import digest
from era.retrieval.query_selection import validate_semantic_reading


def _require(ok: object, code: str) -> None:
    if not ok:
        raise ValueError("delivery_scope_" + code)


def _selection(decision: dict) -> dict:
    _require(decision.get("action") == "select", "not_selected")
    rows = decision["selections"]
    values = {row["id"]: {k: v for k, v in row.items() if k != "id"} for row in rows}
    _require(len(values) == len(rows) and values, "duplicate_id")
    return values


def _proof(row: dict) -> tuple:
    return row["version"], row["body_sha256"], row["body_quote"], sorted(row["coverage"])


def _confirmed(trace: dict, cards: list[dict], question: str | None) -> dict:
    final = _selection(trace["decision"])
    pair = (_selection(trace["readings"]["fa"]), _selection(trace["readings"]["verifier"]))
    review = trace.get("evidence_review") or {}
    if review.get("status") == "confirmed":
        from era.retrieval.query_reconciliation import reconciliation_candidate

        if question is None:
            raise ValueError("delivery_scope_reconciliation_needs_question")
        _require(all(review["votes"].get(role) is True for role in ("fa", "verifier")), "review_votes")
        joint = reconciliation_candidate(cards, question, pair)
        _require(joint is not None and joint[0] == final and joint[1] == review["omitted_ids"], "joint_evidence")
    else:
        for choices in pair:
            _require(choices.keys() == final.keys(), "readings")
            _require(all(_proof(row) == _proof(choices[key]) for key, row in final.items()), "reading_mismatch")
    if question is not None:
        checked = validate_semantic_reading(final, cards, question)
        _require(all(item["matched"] for item in checked.values()), "unmatched")
    return final


def project_delivery(reply: dict, trace: dict, cards: dict | list, *, question: str | None = None) -> list[dict]:
    """Bind projected passages to the host's immutable QueryFA trace and admitted catalog.

    Supply the exact current question on every host path, including clarification.
    A projection must still be matched to the actual worker receipt before use.
    Dependent bundles require their own scope proof and are withheld as a unit.
    """
    if reply.get("status") != "ready":
        return []
    _require(digest({k: v for k, v in reply.items() if k != "response_sha256"}) == reply["response_sha256"], "reply")
    _require(reply["query_id"] == trace["query_id"] and reply["catalog_sha256"] == trace["catalog_sha256"], "binding")
    if question is not None:
        _require(reply["question_sha256"] == digest(question), "question")
    index = cards if isinstance(cards, dict) else {c["id"]: c for c in cards}
    _require(len(index) == len(cards), "catalog")
    chosen = _confirmed(trace, list(index.values()), question)
    materials = reply["materials"]
    _require(materials and len({m["id"] for m in materials}) == len(materials), "materials")
    if any(m.get("role") != "answer" for m in materials):
        return []
    out = []
    for m in materials:
        key = m["id"]
        _require(key in chosen and key in index, "missing_source")
        choice, card = chosen[key], index[key]
        body = card["body"]
        sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
        _require(m["applicability"] == "TRUE" and m["diagnostic_only"] is False, "applicability")
        _require(key == card["id"] and m["version"] == choice["version"] == card["version"], "version")
        _require(m["body"] == body and sha == m["body_sha256"] == choice["body_sha256"], "body")
        coverage = sorted(choice["coverage"])
        _require(coverage and sorted(m["coverage"]) == coverage, "coverage")
        quote = choice["body_quote"]
        pos = body.find(quote)
        _require(quote.strip() and len(quote) <= 2000 and pos >= 0 and body.find(quote, pos + 1) < 0, "span")
        full = quote == body
        scope = "full" if full else "partial"
        # Effect ids describe a whole reviewed contract. A quote alone cannot license
        # any of its omitted assertions, even when it happens to contain an API name.
        effects = [p["id"] for p in (card.get("beacon") or {}).get("post", [])] if full else []
        delivery_id = "D" + digest([reply["query_id"], reply["response_sha256"], key, pos, quote])[:16]
        boundary = (
            "Complete procedure. Recheck all prerequisites here." if full else "Only the quoted substep applies. No other action or task completion is implied."
        )
        text = f"[{delivery_id}] {boundary}\n{quote}"
        out.append(
            dict(
                id=key,
                version=m["version"],
                body_sha256=sha,
                delivery_id=delivery_id,
                scope=scope,
                coverage=coverage,
                quote=quote,
                start=pos,
                end=pos + len(quote),
                text=text,
                effect_ids=effects,
            )
        )
    return out


def external_worker_prompt(base: str, *, learning: bool) -> str:
    """Era owns the requested JSON contract. Only the host chooses the learning phase."""
    if type(learning) is not bool:
        raise ValueError("external_worker_phase")
    if not learning:
        return base + "\nEra is read-only for this attempt. Report observed actions only. Do not submit new experience."
    old = 'ONLY with a JSON object with one string "observed".'
    base = base.replace(old, 'with the JSON object specified by Era below. For "observed":')
    return (
        base
        + """
ERA EXTERNAL WORKER REPORT
After finishing, return exactly one JSON object with three fields. Use no tools to submit it.
1. "observed" is your short factual account, following the privacy and length limits above.
2. "positive_experience" is an array of {"delivery_id":"D…","steps":[1,2]} items. Include only
advice you actually used with positive observed effects. Copy the bracketed reference without
brackets and list the real simulator steps supporting those effects AFTER receiving the advice.
Use [] for no supported use or an empty memory bank. Do not claim credit just for reading.
3. "new_experience" can report one useful step you discovered without any prior material.
Supply null if unsupported, or {"step":3,"operation":"app.operation","prerequisite":"…",
"action":"…","observed_effect":"…","limits":"…"}. Use the real successful step and API name.
Name the prerequisite, action, locally observed effect and limits in short generic sentences
(at most 240 characters each). Include only what happened here. A useful local step can occur
even in an incomplete task. Do not claim overall success, disclose identifiers, names, private
values or copy simulator output. Delivery references are the only IDs allowed.
"""
    )


def grounded_worker_step(proposal: object, observed: list[tuple[int, str]], *, learning: bool) -> dict | None:
    """Admit a nomination to review, never straight into memory or into a credit decision."""
    if learning is not True or type(proposal) is not dict:
        return None
    fields = ("prerequisite", "action", "observed_effect", "limits")
    if set(proposal) != {"step", "operation", *fields}:
        return None
    n, op = proposal["step"], proposal["operation"]
    if type(n) is not int or n < 1 or type(op) is not str or not re.fullmatch(r"[a-z][a-z_0-9]{0,47}\.[a-z][a-z_0-9]{0,63}", op) or (n, op) not in observed:
        return None
    safe = {}
    for field in fields:
        text = proposal[field]
        if (
            type(text) is not str
            or not 3 <= len(text.strip()) <= 240
            or re.search(
                r"(?i)@|https?://|[/\\]|[\x00-\x1f]|\d{3,}|\$|\b[A-Za-z0-9_-]{45,}\b"
                r"|(?:password|token|secret|authorization|bearer)\s*[:= ]\s*\S+",
                text,
            )
        ):
            return None
        safe[field] = text.strip()
    return dict(step=n, operation=op, **safe)
