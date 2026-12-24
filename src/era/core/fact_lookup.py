"""Narrow one directed lookup within the caller's already authorized cards."""

from __future__ import annotations

import hashlib
import re

from .fact_binding import contains, explicit_denial, norm
from .fact_vocabulary import canonical_pair, directed_fact
from .read_policy import simple_question
from . import read_paraphrase, decision_policy, fact_dimensions, evidence_policy

_EXCLUDED = re.compile(
    r"\b(?:not|except|never|no|excluding|without|only|according|per|source|instead|unless|before|after|latest|previous|current|"
    r"update|remove|delete|send|revoke|change|grant|write|execute|ignore|and|or|if|cancel\w*|withdraw\w*|approval|using|via|"
    r"если|отмен\w*|отозв\w*|при|по данным|отзыв\w*|"
    r"не|нет|только|без|кроме|исключая|согласно|источник\w*|замени\w*|удали\w*|отзови\w*|или|и)\b|n['’]t\b",
    re.I,
)
_TIME = re.compile(
    r"\b(?:\d+|today|yesterday|tomorrow|this|last|next|сегодня|завтра|вчера|прошл(?:ый|ой|ом|ое|ую|ые|ых|ого|ому|ыми|ым|ая)|следующ\w*|"
    r"(?:январ|феврал|март|апрел|ма[ейя]|июн|июл|август|сентябр|октябр|ноябр|декабр|зим|весн|осен)\w*|лет(?:о|ом|а|у|е|ний|няя|нюю|нее|нем)?|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|spring|summer|autumn|winter)\b",
    re.I,
)


def _name(text: str) -> str:
    return norm(text).replace("’", "'")


def _reviewed_pairs(situation: dict, text: str) -> set[tuple[str, str]]:
    """Recover two original alternatives only from a question-bound, dual receipt."""
    review = situation.get("encoding_evidence", {}).get("review", {})
    receipt = review.get("alignment", {})
    if receipt.get("policy") != read_paraphrase.POLICY or review.get("action", {}).get("source_quote") != text or not read_paraphrase.valid(situation, receipt):
        return set()
    pairs = {canonical_pair(o["goal"], o["relation"]) for o in receipt["options"] if directed_fact(o["goal"], o["relation"])}
    return pairs if len(pairs) == 2 else set()


_ABSOLUTE = re.compile(
    r"\b(?:absolute|cash|monetary|dollars?|euros?|pounds?|currency|usd|gbp|rub|eur|percentage points?|basis points?|рубл\w*|доллар\w*|евро)\b|[$€£₽]", re.I
)
_RELATIVE = re.compile(r"\b(?:percentage|percent|fraction|proportion|relative|ratio|процент\w*)\b|%", re.I)
_MAGNITUDE = frozenset({"quantity", "size", "amount", "magnitude", "value", "extent"})
_RATIO = frozenset({"ratio", "fraction", "proportion", "percentage", "percent"})


def _measurement_candidate(given: tuple[str, str], pair: tuple[str, str], text: str) -> bool:
    """Nominate a unit-bearing observation for an open quantity, never convert or alias it."""
    if not simple_question(text) or _ABSOLUTE.search(text) or _RELATIVE.search(text):
        return False
    subject, _, measured = given[1].partition(" to ")
    requested, _, target = pair[1].partition(" to ")
    words = measured.split()
    if subject != requested or len(words) < 3 or words[-1] not in _RATIO:
        return False
    wanted = target.split()
    if wanted[-1] in _MAGNITUDE:
        wanted.pop()
    return wanted == words[:-1]


def _verified_candidate(card: dict, given: tuple[str, str], pair: tuple[str, str], text: str) -> bool:
    """Nominate a qualified attribute for two semantic votes, without certifying a match."""
    if len(card.get("origins", ())) < 2 or not simple_question(text):
        return False
    subject, _, full = given[1].partition(" to ")
    requested, _, target = pair[1].partition(" to ")
    words = full.split()
    if subject != requested or len(words) != 2 or words[-1] != target or words[0] == target:
        return False
    query = _name(text)
    return contains(_name(card["claim"]["subject"]), query) and contains(target, query) and contains(subject, query)


def _bound(claim: dict) -> bool:
    """Check literal support before sending a nonidentical address for semantic review."""
    evidence = _name(claim.get("statement", ""))
    return (
        claim.get("polarity") == "positive"
        and directed_fact(claim["goal"], claim["relation"])
        and not explicit_denial(evidence)
        and all(contains(_name(claim.get(key, "")), evidence) for key in ("subject", "value"))
    )


def scope_key(card: dict) -> tuple[str, str, str]:
    """Return the subject, period and polarity of a previously checked candidate."""
    c = card["claim"]
    return _name(c["subject"]), norm(c["period"]), c["polarity"]


def select(cards: list[dict], situation: dict, text: str, *, field: str = "", answer: str = "", review_only: bool = False) -> tuple[str, list[dict], dict]:
    """Only subject or period may be clarified. A reader cannot assert truth or set permissions."""
    reasons: dict[str, str] = {}
    if not cards:
        return "empty", [], reasons
    if field and decision_policy.declined(answer):
        return "declined", [], {c["id"]: "declined" for c in cards}
    if not directed_fact(situation["goal"], situation["relation"]):
        return "unknown_relation", [], {c["id"]: "unknown_relation" for c in cards}
    original = text
    if "?" not in text and not re.search(r"[\n\r]", text):
        question = re.sub(r"^(?:please tell me|tell me|подскажите|скажи(?:те)?)\s+", "", text.strip(), flags=re.I).removesuffix(".") + "?"
        if simple_question(question):
            text = question
    base_question = evidence_policy.attribution_query(text)
    attributed = base_question != text
    if attributed:
        # Keep the entire predicate and both named sources in the evidence
        # review. Only the conjunction internal to this pair is non-operative.
        tail = text[len(base_question) - 1 :]
        if _EXCLUDED.search(re.sub(r"\s+and\s+", " ", tail, count=1, flags=re.I)):
            return "restricted", [], {c["id"]: "restricted_question" for c in cards}
        text = base_question
    if not text.strip().endswith("?") or text.count("?") != 1 or _EXCLUDED.search(text) or re.search(r"[;!\n\r]", text):
        return "restricted", [], {c["id"]: "restricted_question" for c in cards}
    pair = canonical_pair(situation["goal"], situation["relation"])
    aliases = _reviewed_pairs(situation, original)
    by_relation = []
    for card in cards:
        claim = card["claim"]
        if attributed:
            pair_required = evidence_policy.attributed_pair(original)
            if (
                not pair_required
                or pair_required != evidence_policy.attributed_pair(claim["statement"])
                or pair_required != evidence_policy.attributed_pair(card.get("quote", ""))
            ):
                reasons[card["id"]] = "source_pair_mismatch"
                continue
            card = dict(card, has_requirements=True, requires_alignment=True)
        given = canonical_pair(claim["goal"], claim["relation"])
        unit = given[1].split()[-1] if given[1] else ""
        if (_ABSOLUTE.search(text) and unit in _RATIO) or (unit in _MAGNITUDE and _RELATIVE.search(text)) or fact_dimensions.unit_mismatch(text, claim):
            reasons[card["id"]] = "unit_mismatch"
        elif review_only and _bound(claim) and contains(claim["subject"], text):
            # Only the host can request nomination for adjudication. This never approves an answer.
            by_relation.append(dict(card, has_requirements=True, requires_alignment=True, semantic_review=True))
        elif given == pair and not aliases and not review_only:
            by_relation.append(card)
        elif _bound(claim) and (
            (given in aliases and read_paraphrase.anchored_modifier(list(aliases), text, claim["statement"]))
            or (
                not aliases
                and (
                    read_paraphrase.anchored_modifier([given, pair], text, claim["statement"])
                    or _measurement_candidate(given, pair, text)
                    or _verified_candidate(card, given, pair, text)
                )
            )
        ):
            # Nomination is provisional. The full evidence must receive both votes.
            by_relation.append(dict(card, has_requirements=True, requires_alignment=True))
        else:
            reasons[card["id"]] = "other_relation"
    if not by_relation:
        return "empty", [], reasons
    if not review_only and "other_relation" in reasons.values():
        peers = [c for c in cards if reasons.get(c["id"]) == "other_relation" and fact_dimensions.comparable(c, by_relation)]
        for peer in peers:
            reasons.pop(peer["id"])
            by_relation.append(dict(peer, has_requirements=True, requires_alignment=True))
    neutral = bool(field) and decision_policy.neutral_answer(answer)
    if neutral:
        # Never treat a non-answer as a subject, period, denial, or new fact.
        field, answer = "", ""
    subjects = {s for s, _, _ in map(scope_key, by_relation) if (s == _name(answer) if field == "subject" else contains(s, _name(text)))}
    if not subjects and not field and not any(s[0].isupper() for s in re.findall(r"[^\W\d_]+", text)[1:]) and not _TIME.search(text):
        return "subject", by_relation, reasons
    # Prefer the exact long name if all competing mentions are strictly nested.
    if len(subjects) > 1:
        subjects = {s for s in subjects if not any(s != longer and contains(s, longer) for longer in subjects)}
    if len(subjects) != 1:
        return "empty", [], {**reasons, **{c["id"]: "different_or_multiple_subjects" for c in by_relation}}
    subject = subjects.pop()
    candidates = []
    for card in by_relation:
        s, p, _ = scope_key(card)
        if s != subject or fact_dimensions.extra_name(text, s, p, card["claim"], reviewed=bool(card.get("requires_alignment"))):
            reasons[card["id"]] = "subject_mismatch"
        else:
            candidates.append(card)
    periods = {p for _, p, _ in map(scope_key, candidates)}
    specified = {p for p in periods if p and (p == norm(answer) if field == "period" else contains(p, text))}
    if periods and periods != {""} and not specified and not field and not _TIME.search(text):
        return "period", candidates, reasons
    if len(specified) > 1 or (not specified and (field == "period" or periods != {""})):
        return "empty", [], {**reasons, **{c["id"]: "period_mismatch" for c in candidates}}
    period = next(iter(specified), "")
    residue = _name(text)
    for part in (subject, period):
        if part:
            residue = residue.replace(part, " ")
    result = []
    for card in candidates:
        if _TIME.search(residue) or re.search(r"\b(?:[ivx]{2,}|jr|sr|ii|junior|senior)\b", residue) or scope_key(card)[1] != period:
            reasons[card["id"]] = "period_mismatch"
        else:
            result.append(card)
    if review_only:
        selected = fact_dimensions.narrow(result, pair[1])
        reasons.update({c["id"]: "other_relation" for c in result if c not in selected})
        result = selected
    return ("selected" if result else "empty"), result, reasons


def advisory(card: dict, state: str) -> dict:
    """The evidence type is part of the content consumed by text-only clients."""
    if state not in {"confirmed", "attributed"}:
        raise ValueError("unresolved_fact")
    label = "Independently corroborated" if state == "confirmed" else "Reported by a contributor, unverified"
    body = label + ": " + card["claim"]["statement"]
    return dict(
        id=card["id"], version=card["version"], mode="advice_only", executable=False, body=body, content_sha256=hashlib.sha256(body.encode()).hexdigest()
    )
