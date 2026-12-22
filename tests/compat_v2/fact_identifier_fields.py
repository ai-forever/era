"""Bind an opaque identifier to its own assignment in the original text."""

from __future__ import annotations

import re


_OBJECTS = {
    "batch": r"batch|lot|партия|партии",
    "invoice": r"invoice|сч[её]т[а]?|накладн(?:ая|ой)",
    "order": r"order|заказ[а]?",
    "shipment": r"shipment|отправлени[ея]",
    "machine": r"machine|машин[аы]",
    "product": r"product|товар[а]?",
    "ticket": r"ticket|тикет[а]?",
    "customer": r"customer|client|клиент[а]?",
    "vendor": r"vendor|supplier|поставщик[а]?",
    "contract": r"contract|договор[а]?",
}
_OBJECT = "|".join(_OBJECTS.values())
_GENERIC = r"serial(?:\s+number)?|id|identifier|number|code|sku|(?:серийный\s+)?номер|идентификатор|код"
_FIELD = re.compile(
    rf"(?<!\w)(?:(?P<first>{_OBJECT})(?:[\s._-]+(?:{_GENERIC}))?|(?P<generic>{_GENERIC})(?:\s+(?:of\s+(?:the\s+)?)?(?P<last>{_OBJECT}))?)(?!\w)"
    r"\s*(?:(?:is|equals?|равен|это|стал|на|to)\s+)?(?:[:=—]\s*)?(?:№|#)?\s*[«'\"“]?"
    r"(?P<value>[\w]+(?:[./:#\-\u2010\u2011][\w]+)*)",
    re.I,
)
_BOUNDARY = re.compile(r"(?:[.!?;,\n]|\b(?:and|but|и|но)\b)", re.I)
_OLD = re.compile(r"\b(?:previous\w*|former|prior|old|example|предыдущ\w*|прежн\w*|стар\w*|пример\w*)\b", re.I)
_UPDATE = re.compile(r"\b(?:new|now|current|correction|update[ds]?|change[ds]?|corrected|нов\w*|теперь|текущ\w*|исправ\w*|измен\w*|поправк\w*)\b", re.I)
_AMBIGUOUS = re.compile(r"\s*(?:[/\\:#~+\-–—]|\.\w|,\d|\d|\b(?:or|to|или|до)\s+[\w])", re.I)


def _object(word: str) -> str:
    return next((name for name, aliases in _OBJECTS.items() if re.fullmatch(aliases, word, re.I)), "")


def _field_keys(fact: str) -> set[str]:
    words = re.split(r"[\s._-]+", fact.casefold())
    specific = {_object(word) for word in words} - {""}
    if specific:
        if "batch" in specific and "serial" in words:
            specific.add("serial")
        if "machine" in specific:
            specific.add("code")
        return specific
    owners = {word for word in words if not re.fullmatch(_GENERIC, word)}
    return owners or {_key(word) for word in words}


def _key(label: str) -> str:
    word = label.casefold().split()[0]
    return {"номер": "number", "серийный": "serial", "код": "code", "идентификатор": "id", "identifier": "id"}.get(word, word)


def _assignments(text: str, keys: set[str]) -> list[re.Match[str]]:
    found = []
    for match in _FIELD.finditer(text):
        key = _object(match["first"] or match["last"] or "") or _key(match["generic"])
        if match["generic"] and not match["last"]:
            # Unknown owner labels are not aliases for a bare serial / ID.
            owner = re.search(r"(\w+)[\s._-]+$", text[: match.start()])
            if owner and owner[1].casefold() not in {"the", "a", "new", "current", "and", "и", "новый", "текущий"}:
                key = owner[1].casefold()
        if key in keys:
            found.append(match)
    return found


def bound_identifier(fact: str, quote: str, start: int, end: int, preceding: str, following: str) -> bool:
    """Require the complete assigned token, then compare revisions of that field only."""
    keys = _field_keys(fact)
    current = next((m for m in _assignments(quote, keys) if m.span("value") == (start, end)), None)
    if current is None or _AMBIGUOUS.match(quote, end):
        return False
    literal = quote[start:end]
    before = preceding + quote[: current.start()]
    updated = _UPDATE.search(_BOUNDARY.split(before)[-1])
    for context, earlier in ((before, True), (quote[end:] + following, False)):
        if earlier and updated:
            continue
        for other in _assignments(context, keys):
            scope = _BOUNDARY.split(context[: other.start()])[-1]
            if not _OLD.search(scope) and other["value"] != literal:
                return False
    return True
