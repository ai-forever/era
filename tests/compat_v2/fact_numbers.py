"""Legacy phrase-based number checks for historical task text receipts."""

from __future__ import annotations

import re

from .fact_identifier_fields import bound_identifier as bound_identifier
from era.core.number_literals import _CURRENCIES, _CURRENCY, _NUMBER, _POSITIVE, _SCALE, _SCALES, _SIGN, _mantissa, _minor_units, _same_value
from era.core.situation_fragments import _MAX_QUOTE, _spans


_NUMERIC_STRING = re.compile(r"[+−\-]?\d+(?:[.,]\d+)?")
_LABEL = re.compile(
    r"\b(?:amount|payment|price|fee|total|sum|transfer|pay|send|remit|bill|approved\s+(?:value|transfer)|утвержден[оа]|сумм[ауыое]?|цен[ауыое]?|"
    r"плат[её]ж[ау]?|оплат[ауе]|стоимость|итого|перевод|перевести|переведите|оплатите|перечислите)\b",
    re.I,
)
_PERIOD = r"за\s+(?:час|день|сутки|неделю|месяц|квартал|год)"
_ATTRIBUTION = (
    r"(?:recorded|reported|entered|documented|confirmed|verified|posted|approved)\s+by\s+"
    r"(?:[a-z][a-z-]*\s+){1,3}(?:is|equals)"
)
_EXACT = re.compile(
    r"\s*(?:(?:is|equals?|of|to\s+pay|due|exactly|precisely|only|confirmed\s+at|равн[ао]?|ровно|составляет|точно|"
    r"remains|now|currently|charged(?:\s+for\s+\w+)?\s+(?:was|is)|(?:has\s+)?(?:changed|updated|corrected)\s+to|"
    r"оплаты|к\s+(?:оплате|переводу|перечислению)|заказа|перевода|плат[её]жа|взноса|составил[ао]?|теперь|"
    r"по\s+(?:акту(?:\s+сверки)?|(?:новому\s+)?тарифу|договору|сч[её]ту)|"
    rf"{_ATTRIBUTION}|{_PERIOD}|аренды|проката|найма|хранения|обслуживания|перевозки|доставки|"
    r"операции|договора|корректировки|в\s+ведомости|строго\s+равн[ао]?|(?:изменена|исправлена|заменена)\s+на|на)\b\s*|"
    rf"(?:в|in)\s+{_CURRENCY}\s*|[:=]\s*)*",
    re.I,
)
_QUALIFIED = re.compile(
    r"[~≈≃≅<>≤≥±≠]|\b(?:approx\w*|estimated?|roughly|nearly|almost|about|around|between|from|minimum|maximum|min|max|up\s+to|"
    r"at\s+(?:least|most)|less|more|under|over|exceeds?|range|limit|give\s+or\s+take|plus\s+or\s+minus|"
    r"прим[её]рн\w*|около|порядка|почти|ориентир\w*|приблиз\w*|менее|более|больше|меньше|выше|ниже|"
    r"оценоч\w*|оценк\w*|миним\w*|максим\w*|диапазон\w*|лимит\w*)\b",
    re.I,
)
_OTHER = re.compile(r"\b(?:discount|percent\w*|balance|quantity|commission|скидк\w*|процент\w*|остат\w*|количеств\w*|комисси\w*)\b", re.I)
_ENDING = re.compile(
    r"^(?:$|[.!;](?:\s|$)|,(?!\s*(?:\d|[+\-−]|or\b|или\b))|(?:after|including|in\s+(?:the|an?|this)|после|включая|"
    rf"{_PERIOD}(?=[.,;!]|$)|по\s+(?:сч[её]ту|заказу|накладной|договору)|for\s+(?:invoice|order|contract))\b)",
    re.I,
)
_UNFINISHED = re.compile(r"(?:[\d+\-−﹣－＋﹢–—±(./~<>≈≤≥]|\b(?:plus|minus|плюс|минус))$", re.I)
_ABBREVIATION = re.compile(r"\b(?:тыс|млн|млрд|трлн|руб|р|approx)\.$", re.I)
_CONTINUATION = re.compile(rf"(?:\d|{_SIGN}|{_CURRENCY}|{_SCALE}|[)%‰±/<>≈≤≥…]|(?:or|to|and|или|до|по|и)\b)", re.I)
_BARE_NUMBER = re.compile(rf"(?:\d|(?<![^\W\d]){_SCALE}\.?)$", re.I)
_SIGN_WORD = r"positive|negative|положительн\w*|отрицательн\w*"
_SIGN_PROPERTY = re.compile(
    rf"(?:\b(?:its\s+|the\s+)?(?:sign|знак)(?:\s+(?:of\s+the\s+amount|суммы))?\s*(?:is\s+|[:=]\s*)?(?P<post>{_SIGN_WORD}|{_SIGN})"
    rf"|\b(?:with\s+(?:a\s+)?)?(?P<pre>{_SIGN_WORD})\s+(?:sign|знак)\b)",
    re.I,
)
_PREFIX_SIGN = re.compile(rf"\b({_SIGN_WORD})\b", re.I)
_NAMED_SIGN = re.compile(rf"\b(?:со\s+знаком|with\s+(?:the\s+)?sign)\s*[:=]?\s*({_SIGN_WORD}|{_SIGN})\s*[,]?$", re.I)
_CHANGE = re.compile(
    r"\b(?:(?:выросла|снизилась|уменьшилась|увеличилась|изменилась|сократилась|поднялась)\s+с\s+(?P<ru>[^;!?]+?)\s+до|"
    r"(?:(?:was|has\s+been)\s+)?(?:revised|updated|adjusted|corrected|changed|increased|decreased|reduced|raised|rose|fell|dropped)"
    r"\s+from\s+(?P<en>[^;!?]+?)\s+to)$",
    re.I,
)
_SIGN_LABEL = re.compile(r"\b(?:(?:the|its)\s+)?(?:sign|знак)\b", re.I)
_UNIT_LABEL = re.compile(r"\b(?:values?|amounts?|figures?|значени\w*|суммы)\s+(?:(?:are|given|stated|приведен\w*|указан\w*)\s+)*(?:in|в)\s+", re.I)
_VALUE_UNIT = re.compile(_UNIT_LABEL.pattern + rf"(?:(?P<scale>{_SCALE})\.?(?:\s+(?:of\s+)?)?)?(?P<unit>{_CURRENCY})?", re.I)
_IN_CURRENCY = re.compile(rf"\b(?:in|в)\s+({_CURRENCY})", re.I)
_REVISION = re.compile(
    r"\b(?:final|corrected|updated|changed|replaced|revised|correction|instead|now|new|окончательн\w*|итогов\w*|"
    r"исправ\w*|замен\w*|измен[её]н\w*|поправк\w*|теперь|нов\w*)\b",
    re.I,
)
_PART = re.compile(r"[,;](?!\d)|(?<=[.!?])(?<!\bapprox\.)\s+|\n+", re.I)


def _revision(prefix: str) -> re.Match[str] | None:
    change = _CHANGE.search(prefix.rstrip())
    if not change:
        return None
    prior = _NUMBER.fullmatch(change["ru"] or change["en"])
    if not prior or _mantissa(prior["body"], True) is None or _negative(prior, "", "", None) is None:
        return None
    return change


def revision_prefix(current: str) -> str:
    """A past-tense revision makes its input historical, not the resulting charge."""
    change = _revision(current)
    if change and change[0].casefold().startswith("was"):
        return current[: change.start()] + current[change.start() + 3 :]
    return current


def _continues(previous: str, text: str, left: int) -> bool:
    if _SIGN_PROPERTY.match(text, left) or _SIGN_LABEL.match(text, left) or _UNIT_LABEL.match(text, left):
        return True
    if _UNIT_LABEL.search(previous) and _LABEL.match(text, left):
        return True
    if previous[-1] in ".!?;。！？；" and not _ABBREVIATION.search(previous):
        return False
    # A bare number or magnitude may still acquire a unit on the next line.
    # Unknown units must be seen by the equality check as well.
    return bool(_BARE_NUMBER.search(previous) or _CONTINUATION.match(text, left) or _QUALIFIED.match(text, left) or previous.casefold().endswith("approx."))


def amount_span(text: str, cited_start: int) -> tuple[int, int] | None:
    """Reconstruct the original fragments covering a line-wrapped amount.

    A sign may be cited without its digits, or vice versa. A magnitude
    abbreviation may also split the digits from the currency. Both verification
    passes derive the same boundaries from the host's text, never from the FA.
    """
    start = end = -1
    cited = False
    for left, right in _spans(text):
        if end >= 0:
            previous = text[max(start, end - _MAX_QUOTE) : end]
            if not _continues(previous, text, left):
                if cited:
                    break
                start = left
        else:
            start = left
        cited |= left == cited_start
        end = right
    return (start, end) if cited and end - start <= _MAX_QUOTE else None


def numeric_value(value: object) -> bool:
    """Recognize numerical claims while keeping Boolean capabilities separate."""
    return type(value) in (int, float) or isinstance(value, str) and _NUMERIC_STRING.fullmatch(value) is not None


def _currency_matches(fact: str, match: re.Match[str], before: str, declaration: re.Match[str] | None) -> bool:
    units = [match[name] for name in ("outer", "prefix", "suffix", "outside") if match[name]]
    units.extend(_IN_CURRENCY.findall(before))
    if declaration and declaration["unit"]:
        units.append(declaration["unit"])
    codes = {code for u in units for code, pattern in _CURRENCIES.items() if re.fullmatch(pattern, u, re.I)}
    if match["unit"]:
        valid = {"rub"} if match["unit"].casefold().startswith("коп") else {"usd", "eur"}
        if not codes or not codes <= valid:
            return False
    fields = re.split(r"[\s._-]+", fact.casefold())
    expected = {code for code, pattern in _CURRENCIES.items() if any(re.fullmatch(pattern, word) for word in fields)}
    return len(codes) <= 1 and (not expected or codes == expected)


def _amount_context(before: str, after: str) -> bool:
    parts = _PART.split(before)
    clause = parts[-1]
    labels = list(_LABEL.finditer(clause))
    if _QUALIFIED.search(clause) or _OTHER.search(clause):
        return False
    if not _REVISION.search(clause) and any(_LABEL.search(part) and not _UNIT_LABEL.search(part) for part in parts[:-1]):
        return False
    if after.startswith(","):
        tail = after[1:].lstrip()
        if _QUALIFIED.match(tail) or (_LABEL.search(tail) and re.search(r"\d", tail)):
            return False
    if not (_ENDING.match(after) or _SIGN_PROPERTY.match(after) or _VALUE_UNIT.match(after)):
        conjunction = re.match(r"(?:and|и)\s+", after, re.I)
        if not conjunction or not _OTHER.match(after, conjunction.end()):
            return False
    # Only a supported equality phrase may separate a field from its number.
    # Other units, comparisons and both endpoints of an interval stay unknown.
    return bool(_EXACT.fullmatch(clause[labels[-1].end() :])) if labels else not before.strip()


def current_amount(quote: str, start: int, end: int, preceding: str, following: str) -> bool:
    """Reject qualifications or changes omitted from the proposed monetary fact."""
    if _SIGN_LABEL.search(following) or _UNIT_LABEL.search(following):
        return False
    for part in _PART.split(quote[end:] + following):
        if _LABEL.search(part) and _REVISION.search(part):
            return False
        if _QUALIFIED.search(part) and re.search(r"\b(?:this|it|which|value|amount|это|значени\w*|сумм\w*)\b", part, re.I):
            return False
    return True


def _negative(match: re.Match[str], before: str, after: str, named_sign: str | None) -> bool | None:
    """Combine the literal, adjective and sign property without preferring conflicting evidence."""
    sign = match["sign"] or match["inner"]
    if (sign and match["open"]) or (match["sign"] and match["inner"]):
        return None
    if sign in ("–", "—") and re.match(r"[–—]\s", match[0]):
        return None
    hints = _PREFIX_SIGN.findall(before)
    if named_sign:
        hints.append(named_sign)
    if _SIGN_LABEL.search(_SIGN_PROPERTY.sub("", after)):
        return None
    hints.extend(m["post"] or m["pre"] for m in _SIGN_PROPERTY.finditer(after))
    if sign:
        hints.append(sign)
    signs = {True} if match["open"] else set()
    for hint in hints:
        key = hint.casefold()
        signs.add(key not in _POSITIVE and not key.startswith(("positive", "положительн")))
    if len(signs) > 1:
        return None
    return True in signs


def number_matches(value: object, quote: str, fact: str, *, amount: bool, identifier: bool) -> list[tuple[int, int]]:
    """Return original spans of whole, unambiguous signed literals."""
    found = []
    for match in _NUMBER.finditer(quote):
        before, after = quote[: match.start()].rstrip(), quote[match.end() :].lstrip()
        named = _NAMED_SIGN.search(before) if amount else None
        if named:
            before = before[: named.start()].rstrip()
        # A directional change has a prior value and an end value. An interval
        # without an explicit change verb must still fail the equality check.
        change = _revision(before) if amount else None
        if change:
            before = before[: change.start()].rstrip()
        if _UNFINISHED.search(before):
            continue
        if re.match(r"[+\-−–—±)/\d]|[.,]\d", after) or re.match(r"\w", quote[match.end() :]):
            continue
        if identifier:
            if match[0] == str(value):
                found.append(match.span())
            continue
        clause = _PART.split(before)[-1]
        declarations = list(_VALUE_UNIT.finditer(quote)) if amount else []
        declaration = declarations[0] if declarations else None
        if len(declarations) > 1 or (declaration and not (declaration["unit"] or declaration["scale"])):
            continue
        if amount and (not _amount_context(before, after) or not _currency_matches(fact, match, clause, declaration)):
            continue
        negative = _negative(match, clause if amount else "", after if amount else "", named[1] if named else None)
        if negative is None:
            continue
        body = _mantissa(match["body"], amount)
        if body and match["minor"]:
            body = _minor_units(body, match["minor"])
        if body is None:
            continue
        unit_scale = declaration["scale"] if declaration else None
        if (match["scale"] and unit_scale) or (match["unit"] and (match["scale"] or unit_scale)):
            continue
        multiplier = match["scale"] or unit_scale
        scale = next((power for power, pattern in _SCALES.items() if multiplier and re.fullmatch(pattern, multiplier, re.I)), 0)
        if match["unit"] and not match["minor"]:
            scale = -2
        if _same_value(value, ("-" if negative else "") + body, scale):
            found.append(match.span())
    return found
