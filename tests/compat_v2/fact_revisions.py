"""Check an identifier against competing declarations, even those omitted by the model."""

from __future__ import annotations

import re

_KEYS = r"(?:machine\s+(?:code|id|identifier)|batch\s+(?:number|serial)|serial(?:\s+number)?|code|identifier|id|sku|код(?:\s+машины)?|идентификатор(?:\s+машины)?|номер(?:\s+партии)?)"
_ASSIGNMENT = re.compile(
    rf"\b(?P<key>{_KEYS})\b\s*(?:(?:is|equals?|равен|это|будет|стал|на|to)\s+|[:=—]\s*)?"
    r"[«'\"“]?(?P<value>[\w]+(?:[./-][\w]+)*)",
    re.I,
)
_REPLACE = re.compile(
    r"\b(?:corrected|correcting|reassign\w*|amend\w*|errat\w*|typo\w*|mistak\w*|ошиб\w*|опечат\w*|change[ds]?|changing|update[ds]?|switch|replac\w*|supersed\w*|substitut\w*|changed to|"
    r"замен\w*|измен\w*|меняем|смени\w*|поменя\w*|взамен|вместо|исправ\w*|поправк\w*|correction)\b",
    re.I,
)
_REVOKE = re.compile(
    r"\b(?:deactivat\w*|decommission\w*|retired|discontinued|removed from service|blocked|disabled|inactive|заблокирован\w*|отключ\w*|деактив\w*|вывед\w* из эксплуатации|no longer|void|cancel\w*|invalid\w*|expir\w*|withdrawn|revok\w*|больше не|аннулир\w*|недействител\w*|утратил\w* силу|отмен\w*|ист[её]к\w*)\b",
    re.I,
)
_REFERENCE = re.compile(rf"\b(?:{_KEYS}|it|this value|(?:listing|record|entry)|его|него|запис\w*|он|этот код|значени\w*)\b", re.I)
_HISTORIC = re.compile(r"\b(?:old|was|were|prior|previous\w*|example|sample|former|раньше|был\w*|стар\w*|предыдущ\w*|пример\w*)\b", re.I)
_CURRENT = re.compile(r"\b(?:new|now|current|instead|updated|актуальн\w*|нов\w*|теперь|текущ\w*)\b", re.I)
_PREDICATE = re.compile(
    r"(?:is|was|has|remains|stands|must|still|valid|active|unchanged|works|не|был\w*|остав\w*|сохрани\w*|оста[её]тся|действует|работает|сохран[её]н|прежний|верен|актуален|без|или|и)",
    re.I,
)
_NO_CHANGE = re.compile(
    r"\b(?:not|never|не)\s+(?:(?:yet|been|был[оаи]?)\s+){0,2}"
    r"(?:removed|replaced|changed|cancelled|revoked|superseded|disabled|retired|deactivated|отозван\w*|замен[её]н\w*|отмен[её]н\w*)\b",
    re.I,
)
_RETAIN = re.compile(
    r"\b(?:do not|never|не)\s+(?:change|replace|update|switch|revoke|меня\w*|изменя\w*|заменя\w*)"
    r"\b|\b(?:unchanged|without changes?|as is|без (?:каких-либо )?изменени\w*|без поправок|(?:keep|retain|preserve)\s+(?:the\s+)?(?:current\s+)?code)\b",
    re.I,
)
_USE = re.compile(
    r"\b(?:use|используй\w*|применяй\w*|нужен исключительно|требуется исключительно)\s+(?:(?:only|exclusively|instead|только|исключительно|вместо него)\s+)?"
    r"(?:the\s+)?(?:(?:machine code|code|код(?: машины)?)\s+)?(?P<value>[\w]+(?:[./-]\w+)*)",
    re.I,
)
_PART = re.compile(r"(?<=[!?;.])\s+|\n+|,\s+")


_CODE = r"(?:machine\s+(?:code|identifier)|code|код(?:\s+машины)?)"
_TOKEN = r"[\w]+(?:[./-]\w+)*"
_CHANGE = (
    # The field can precede both operands. Bind them to the same explicit
    # transition instead of treating the first identifier as an assignment.
    re.compile(
        rf"\b{_CODE}\s+(?:изменил[аи]?|сменил[аи]?|заменил[аи]?|поменял[аи]?|(?:был\s+)?измен[её]н)\s+с\s+(?P<old>{_TOKEN})\s+на\s+(?P<new>{_TOKEN})(?!\w)",
        re.I,
    ),
    re.compile(
        rf"\b{_CODE}\s+(?:(?:was|has been)\s+)?(?:changed|switched|updated)\s+from\s+(?P<old>{_TOKEN})\s+to\s+(?P<new>{_TOKEN})(?!\w)",
        re.I,
    ),
    re.compile(rf"\b(?:заменил[аи]?|сменил[аи]?|изменил[аи]?)\s+(?:старый\s+)?{_CODE}\s+(?:с\s+)?(?P<old>{_TOKEN})\s+на\s+(?P<new>{_TOKEN})(?!\w)", re.I),
    re.compile(
        rf"\b(?:replaced|changed|switched|updated)\s+(?:the\s+)?(?:old\s+)?{_CODE}\s+(?:from\s+)?(?P<old>{_TOKEN})\s+(?:with|to|by)\s+(?P<new>{_TOKEN})(?!\w)",
        re.I,
    ),
    re.compile(
        rf"\b(?:старый\s+)?{_CODE}\s+(?P<old>{_TOKEN})\s+(?:(?:was|has been)\s+(?:replaced|changed|updated)\s+(?:with|by|to)|(?:заменил[аи]?|сменил[аи]?|изменил[аи]?|(?:был\s+)?замен[её]н)\s+на)\s+(?P<new>{_TOKEN})(?!\w)",
        re.I,
    ),
)


def replacement_side(quote: str, start: int, end: int) -> str | None:
    """Identify both operands of an explicit code change by their positions."""
    for expression in _CHANGE:
        for change in expression.finditer(quote):
            for side in ("old", "new"):
                if change.span(side) == (start, end):
                    return side
    return None


def _key(label: str) -> str:
    if re.search(r"\b(?:serial|batch|партии)\b", label, re.I):
        return "serial"
    if re.search(r"\b(?:machine|code|код|машины)\b", label, re.I):
        return "code"
    return label.casefold()


def retains_identifier(part: str) -> bool:
    """A plain instruction to retain the current code does not assign a new value."""
    return bool(_RETAIN.search(part) and not _ASSIGNMENT.search(part) and not _REVOKE.search(part))


def _conflict(text: str, literal: str, key: str, *, later: bool) -> bool:
    for part in _PART.split(text):
        if not part:
            continue
        labels = list(re.finditer(rf"\b{_KEYS}\b", part, re.I))
        if key and labels and not any(_key(label[0]) == key for label in labels):
            continue
        if later:
            part = _NO_CHANGE.sub(" ", part)
            if not labels and re.match(r"\s*(?:replacement|замена|взамен|вместо)\b", part, re.I):
                return True
            if _RETAIN.search(part) and not _REVOKE.search(part) and not _ASSIGNMENT.search(part):
                continue
            refers = _REFERENCE.search(part) or literal in part
            if (refers or not labels and _REVOKE.match(part.strip())) and _REVOKE.search(part):
                return True
            if refers and _REPLACE.search(part) and not _RETAIN.search(part):
                return True
            # An instruction to use a different code can supersede an assignment
            # without restating the field name. Plain pronouns preserve the code.
            if key == "code" and (use := _USE.search(part)):
                alt = use["value"]
                if alt != literal and (any(c.isdigit() for c in alt) or alt.isupper() and len(alt) > 1):
                    return True
        if _HISTORIC.search(part) and not _CURRENT.search(part):
            continue
        for match in _ASSIGNMENT.finditer(part):
            if key and _key(match["key"]) != key:
                continue
            if match["value"] != literal and not _PREDICATE.fullmatch(match["value"]):
                return True
    return False


def unique_identifier(quote: str, start: int, end: int, preceding: str, following: str, *, fact: str = "", replaced: bool = False) -> bool:
    """A second incompatible assignment is ambiguous unless an explicit update supersedes the first."""
    literal = quote[start:end].strip()
    prefix, suffix = quote[:start], quote[end:]
    scope = _PART.split(prefix)[-1]
    matches = list(re.finditer(rf"\b{_KEYS}\b", scope, re.I))
    key = _key(matches[-1][0]) if matches else ""
    if re.search(r"\b(?:machine|машин\w*)\b", fact.replace(".", " ").replace("_", " "), re.I):
        # A matching word in an adjacent invoice, serial, or job is not a machine code.
        if key and key != "code":
            return False
        if key == "code" and matches and not replaced:
            tail = scope[matches[-1].end() :].strip(" \t:=—-'\"«“")
            if tail and not re.fullmatch(r"(?:is|equals?|равен|это|на|to|стал|now|is now|теперь|№|#)", tail, re.I):
                return False
        if not key:
            candidate = _USE.search(scope + literal)
            if not (
                re.search(r"\b(?:machine|машин\w*)\s*[:=—-]?\s*$", scope, re.I)
                or (candidate and candidate["value"] == literal and _REFERENCE.search(preceding + prefix))
                or (_REPLACE.search(scope) and _REFERENCE.search(preceding + prefix))
            ):
                return False
            key = "code"
    if _REVOKE.search(_NO_CHANGE.sub(" ", _PART.split(suffix)[0])):
        return False
    if _conflict(suffix + "\n" + following, literal, key, later=True):
        return False
    if replaced or _REPLACE.search(scope) or _CURRENT.search(scope) or re.match(r"\s+(?:instead|вместо)\b", suffix, re.I):
        return True
    before_label = prefix[: len(prefix) - len(scope) + matches[-1].start()] if matches else prefix
    return not _conflict(preceding + "\n" + before_label, literal, key, later=False)
