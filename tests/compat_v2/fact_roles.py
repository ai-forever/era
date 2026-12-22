"""Policy for reading declarations, never live state, from a task's original instruction."""

from __future__ import annotations

import re

from .fact_numbers import bound_identifier, current_amount, revision_prefix
from .fact_permissions import permit_granted, permit_context
from .fact_revisions import unique_identifier, retains_identifier, replacement_side
from .fact_routes import valid_endpoint

_MACHINE = re.compile(r"(?:^|[.\s_-])(?:id|serial|identifier|code|sku|machine|batch|number|номер|идентификатор|код)(?:$|[.\s_-])", re.I)
_RUNTIME = re.compile(
    r"\b(?:file|api|endpoint|database|db|service|cache|mail|tool|network|filesystem|host|runtime|"
    r"файл\w*|сервис\w*|инструмент\w*|сет[ьи]|хост\w*|баз[аы]\s+данных)\b.*?"
    r"\b(?:exist\w*|online|access\w*|provided|enabled|present|available|reachable|ready|readable|writable|"
    r"доступ\w*|есть|существ\w*|готов\w*|подключ\w*)\b",
    re.I,
)
_DENIAL = re.compile(
    r"\b(?:not|never|no|false|denied|deny|forbidden|disabled|missing|absent|unavailable|if|unless|whether|may|might|would|could|"
    r"will|should|would|must|planned|waiting|pending|не|нет|без|нужн\w*|следует|надо|будет|ожида\w*|нельзя|лож\w*|отсутств\w*|недоступ\w*|запрещ\w*|отказ\w*|если|ли|возможно|при\s+наличии)\b",
    re.I,
)
_OBSOLETE = re.compile(
    r"\b(?:previous\w*|old|originally|former\w*|before|obsolete|invalid|cancel\w*|prior|used to|yesterday|example|sample|draft|"
    r"was|were|formerly|прошл\w*|предыдущ\w*|прежн\w*|раньше|ранее|вчера|был\w*|бывш\w*|стар\w*|образец|пример\w*|чернов\w*|отмен\w*|устар\w*|запасн\w*)\b",
    re.I,
)
_CORRECTION = re.compile(
    r"^\s*(?:correction\b|instead\b|replace\b|disregard\b|now\b|исправлен\w*\b|поправка\b|теперь\b|вместо\b|замен\w*\b)",
    re.I,
)
_CAPABILITY = re.compile(
    r"\b(?:provided|given|granted|attached|included|supplied|available|approved|authorized|"
    r"предоставлен[аоы]?|доступ(?:ен|на|но|ны)|разреш[её]н[аоы]?|дано|прикрепл[её]н[аоы]?|приложен[аоы]?|выдан[аоы]?|получен[аоы]?|есть)\b",
    re.I,
)
_FROM = re.compile(r"\b(?:from|source|origin|sender|отправитель|return address|из|со|с|откуда|источник|отправлени\w*|пункт отправки|вместо|instead of)\b", re.I)
_BOUNDARY = re.compile(r"[,;]|\b(?:but|rather|instead|но|а|вместо)\b", re.I)
_DEST = re.compile(r"\b(?:destination|dest|target|stand|recipient|receiver|стенд|цель|назначени\w*|получател\w*)\b", re.I)
_AMOUNT = re.compile(r"\b(?:amount|payment|price|fee|total|sum|стоимость|оплата|сумм\w*|цен\w*|плат[её]ж\w*)\b", re.I)


def machine_identifier(fact: str) -> bool:
    """Machine keys are case and format sensitive."""
    return bool(_MACHINE.search(fact))


def _words(fact: str) -> str:
    return re.sub(r"[._-]+", " ", fact).casefold()


_REVOKED = re.compile(
    r"\b(?:withdrawn|revoked|rescinded|expired|revok\w*|invalidated|no longer|отозв\w*|аннулир\w*|ист[её]к\w*|больше не|утратил\w* силу)\b", re.I
)
_PERMIT = re.compile(r"\b(?:permission|permit|разрешени\w*)\b", re.I)
_FIELD_RUNTIME = re.compile(
    r"\b(?:file|api|endpoint|database|db|service|cache|tool|network|filesystem|host|runtime|файл\w*|сервис\w*|инструмент\w*|сет[ьи]|хост\w*|баз[аы] данных)\b",
    re.I,
)
_STATE = re.compile(
    r"\b(?:exists?|online|offline|access\w*|provided|enabled|present|available|reachable|ready|readable|writable|usable|running|healthy|status|connected|active|installed|authenticated|permitted|allowed|granted|authorized|доступ\w*|есть|существ\w*|готов\w*|подключ\w*)\b",
    re.I,
)


def runtime_fact(fact: str) -> bool:
    """Live resources require host observations, whatever the order of the field labels."""
    field = _words(fact)
    return bool(_RUNTIME.search(field) or _FIELD_RUNTIME.search(field) and (_STATE.search(field) or _FIELD_RUNTIME.fullmatch(field)))


def fact_role(fact: str) -> str:
    """Map reserved field names to their contract role; leave free-form fields to the FA."""
    field = _words(fact)
    if _PERMIT.search(field):
        return "permission"
    if machine_identifier(fact):
        return "identifier"
    if _AMOUNT.search(field):
        return "amount"
    if _FROM.search(field):
        return "origin"
    if _DEST.search(field):
        return "destination"
    if _STATE.search(field) or re.search(r"\b(?:has|attached|given)\b", field):
        return "possession"
    return "parameter"


def _superseded(fact: str, literal: str, following: str) -> bool:
    if not following:
        return False
    anchor = re.compile(r"(?<!\w)" + re.escape(literal.strip()) + r"(?!\w)", 0 if machine_identifier(fact) else re.I)
    role = fact_role(fact)
    marker = {"amount": _AMOUNT, "destination": _DEST, "identifier": _MACHINE, "origin": _FROM}.get(role)
    for part in re.split(r"(?<=[.!?;])\s+|\n+", following):
        if role == "identifier" and retains_identifier(part):
            continue
        if _CORRECTION.search(part):
            # An explicitly named correction belongs to its own field. An
            # unqualified replacement keeps the preceding value uncertain.
            keys = {
                key for key, pattern in (("amount", _AMOUNT), ("identifier", _MACHINE), ("destination", _DEST), ("permission", _PERMIT)) if pattern.search(part)
            }
            if not keys or role in keys or anchor.search(part):
                return True
        if role in ("identifier", "destination") and re.search(r"\b(?:use|используй\w*)\b.+\b(?:instead|вместо)\b", part, re.I) and not anchor.search(part):
            return True
        if anchor.search(part) and (
            re.search(r"\b(?:instead|rather than|вместо)\b", part, re.I)
            or (role not in ("destination", "origin") and _DENIAL.search(part))
            or _REVOKED.search(part)
            or _OBSOLETE.search(part)
        ):
            return True
        if marker and marker.search(part) and not anchor.search(part) and not _OBSOLETE.search(part) and not _DENIAL.search(part):
            if re.search(r"\b(?:current|new|correct|actual|updated|теперь|нов\w*|актуальн\w*|верн\w*|исправл\w*|текущ\w*)\b", part, re.I):
                return True
    return False


def _amount_clause(clause: str) -> str:
    """Scope past markers to the amount they describe, preserving actual charges."""
    current = re.split(r"\b(?:and|и)\s+(?=(?:(?:the|теперь)\s+)?(?:amount|total|sum|сумма|итог)\s+(?:now|due|currently|теперь|сейчас))", clause, flags=re.I)[-1]
    current = revision_prefix(current)
    return re.sub(r"\b(amount\s+(?:charged|paid|debited|billed)(?:\s+for\s+[\w-]+){0,1})\s+was\s*$", r"\1 ", current, flags=re.I)


def permits_fact(fact: str, quote: str, start: int, end: int, following: str, *, preceding: str = "") -> bool:
    """Resolve the action, current role and correction scope of a literal occurrence."""
    if runtime_fact(fact) or "?" in quote or _superseded(fact, quote[start:end], following):
        return False
    role = fact_role(fact)
    if role in ("destination", "origin"):
        return valid_endpoint(role, quote, start, end, following, preceding=preceding)
    before = quote[:start]
    after = quote[end:]
    clause = _BOUNDARY.split(before)[-1]
    change = replacement_side(quote, start, end) if role == "identifier" else None
    if change == "old":
        return False
    if change == "new":
        # "Old" modifies the operand that was replaced, not the result.
        clause = re.sub(r"\b(?:old|старый)\s+(?=(?:machine|code|код)\b)", "", clause, flags=re.I)
        clause = re.sub(r"\b(?:was\s+(?=(?:replaced|changed|switched|updated)\b)|был\s+(?=(?:замен|измен)[её]н\b))", "", clause, flags=re.I)
    elif role == "amount":
        clause = _amount_clause(clause)
    if _DENIAL.search(clause) or _OBSOLETE.search(clause) or _REVOKED.search(clause):
        return False
    if _REVOKED.search(_BOUNDARY.split(after)[0]) or re.match(r"\s+(?:is\s+)?(?:not|не|was|were|был\w*)\b", after, re.I):
        return False
    if re.match(r"\s+(?:is\s+)?(?:obsolete|retired|invalid|forbidden|запрещ\w*|отмен\w*)\b", after, re.I):
        return False
    if re.search(r"\b(?:instead of|вместо|rather than)\s+(?:\w+\s+)?$", before, re.I):
        return False
    if re.match(r"^\s*[,;]\s*(?:use|instead use|исправлен\w*|теперь)\b", after, re.I):
        return False
    if role == "amount":
        return current_amount(quote, start, end, preceding, following)
    if role == "identifier":
        if quote[start:end].isdecimal() or re.search(r"\b(?:batch|парти\w*)\b", _words(fact)):
            return bound_identifier(fact, quote, start, end, preceding, following)
        if re.match(r"[:#]\w", after) or re.search(r"\w[:#]$", before):
            return False
        return unique_identifier(quote, start, end, preceding, following, fact=fact, replaced=change == "new")
    return True


def capability_support(fact: str, quote: str, following: str, *, preceding: str = "") -> bool:
    """Require a direct positive statement naming the specific object and property."""
    field = _words(fact)
    if field.endswith(" available") and not re.search(r"\b(?:archive|document|secret)\b", field):
        # Resource availability is never inferred from an instruction. Archive
        # access in an instruction is a declaration only when a grant is explicit.
        return False
    if re.search(r"\barchive\b", field) and not re.search(r"\b(?:granted|attached|provided|прикрепл\w*|предоставлен\w*)\b", quote, re.I):
        return False
    if fact_role(fact) == "permission":
        quote = permit_context(quote)
    if runtime_fact(fact) or _CORRECTION.search(following) or "?" in quote or _REVOKED.search(quote):
        return False
    if _DENIAL.search(quote) or _OBSOLETE.search(quote):
        return False
    if fact_role(fact) == "permission":
        return permit_granted(field, quote, preceding, following)
    for later in re.split(r"(?<=[.!?;])\s+|\n+", following):
        if _REVOKED.search(later) or _DENIAL.search(later) and (_PERMIT.search(later) or _CAPABILITY.search(later)):
            return False
    clauses = re.split(r"(?<=[.!?;])\s+|\n+|,\s+(?:and|и)\s+|\s+(?:but|но|тогда\s+как|whereas)\s+", quote, flags=re.I)
    if len(clauses) > 1:
        return any(capability_support(fact, clause, following) for clause in clauses)
    if not _CAPABILITY.search(quote):
        return False
    if not field:
        return True
    subject = [
        w
        for w in field.split()
        if w
        not in {
            "available",
            "granted",
            "enabled",
            "attached",
            "given",
            "provided",
            "permission",
            "access",
            "exists",
            "is",
            "has",
            "present",
            "order",
            "доступен",
            "есть",
            "доступ",
        }
    ]
    if not subject:
        return False
    for word in subject:
        pattern = {"archive": r"archive|архив\w*", "document": r"document|документ\w*", "secret": r"secret|секрет\w*"}.get(word, re.escape(word))
        if not re.search(r"\b(?:" + pattern + r")\b", quote, re.I):
            return False
    return True
