"""Exact numerical notation shared by typed readings and historical checks.

Only the cited expression and an explicitly cited sign can supply a value.
The owner, time, modality and attribution of that expression come from the readers.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
import re

from ..foundation.semantic_protocol import is_declared_number


_SIGN = r"[+﹢＋\-−﹣－–—]|(?:plus|minus|плюс|минус)\b"
_POSITIVE = {"+", "﹢", "＋", "plus", "плюс"}
_CURRENCIES = {
    "rub": r"₽|rub|руб(?:л(?:ь|я|ей|ям|ях|ями))?|р\.",
    "usd": r"\$|usd|dollars?|доллар(?:а|ов|ам|ах|ы)?",
    "eur": r"€|eur|euros?|евро",
    "gbp": r"£|gbp|pounds?|фунт(?:а|ов|ы)?",
    "jpy": r"jpy|yen|иен(?:а|ы)?",
    "cny": r"cny|yuan|юан(?:ь|я|ей)",
    "inr": r"₹|inr|rupees?",
    "yen_or_yuan": r"¥",
}
_SCALES = {
    3: r"thousands?|k|тыс(?:яч(?:а|и|у|ам|ами|ах)?)?",
    6: r"millions?|mn|млн|миллион(?:а|ов|ы)?",
    9: r"billions?|bn|млрд|миллиард(?:а|ов|ы)?",
    12: r"trillions?|tn|трлн|триллион(?:а|ов|ы)?",
}
_CURRENCY = "(?:" + "|".join(_CURRENCIES.values()) + r")(?![^\W\d])"
_SCALE = "(?:" + "|".join(_SCALES.values()) + r")(?![^\W\d])"
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_MINORS = {name: index for index, name in enumerate(_ONES)}
_MINORS.update({name: index * 10 for index, name in enumerate(_TENS, 2)})
_MINORS.update({"ноль": 0, "нуль": 0})
_MINOR = r"\d{1,2}|" + "|".join(_MINORS)
# Keep all digit groups together, even malformed ones. Never retry a suffix of a
# malformed group as a standalone amount. Offsets always refer to the raw text.
_NUMBER = re.compile(
    rf"(?<![\w./])(?<!\d,)(?:(?P<outer>{_CURRENCY})\s*)?"
    rf"(?:(?P<open>\()\s*)?(?:(?P<sign>{_SIGN})\s*)?"
    rf"(?:(?P<prefix>{_CURRENCY})\s*)?(?:(?P<inner>{_SIGN})\s*)?"
    r"(?P<body>\d+(?:(?:\s+|[.,'’])\d+)*)"
    rf"(?:\s*(?P<scale>{_SCALE})\.?)?(?:\s*(?P<suffix>{_CURRENCY})(?:(?<=руб)\.|\.(?=\s*\)))?)?"
    rf"(?:\s+(?:(?:(?:and|и)\s+)?(?P<minor>{_MINOR})\s+)?(?P<unit>cents?|цент(?:а|ов)?|коп(?:еек|ейки|ейка)?)\b)?"
    rf"(?(open)\s*\)(?:\s*(?P<outside>{_CURRENCY}))?)",
    re.I,
)


def _mantissa(body: str, amount: bool) -> str | None:
    if re.fullmatch(r"\d+(?:[.,]\d+)?", body):
        # A lone separator with exactly three trailing digits is ambiguous.
        if amount and re.fullmatch(r"\d{1,3}[.,]\d{3}", body):
            return None
        return body
    if re.fullmatch(r"\d{1,3}(?:\s+\d{3})+(?:[.,]\d+)?", body):
        return "".join(body.split())
    for group, decimal in ((",", "."), (".", ",")):
        if re.fullmatch(rf"\d{{1,3}}(?:[{group}]\d{{3}})+(?:[{decimal}]\d+)?", body):
            return body.replace(group, "")
    return None


def _minor_units(body: str, minor: str) -> str | None:
    if not body.isdecimal():
        return None
    cents = int(minor) if minor.isdecimal() else _MINORS[minor.casefold()]
    return f"{body}.{cents:02d}"


def _same_value(value: object, token: str, scale: int) -> bool:
    # The only caller (check_number) already rejects any value that is not
    # an int or a finite float before reaching here.
    try:
        # Construct the exponent directly: multiplication can round long integers
        # under the caller's Decimal precision.
        number = Decimal(f"{token.replace(',', '.')}e{scale}")
        return number == Decimal(str(value))
    except (InvalidOperation, ValueError, OverflowError):
        return False


def number_spans(text: str) -> dict[tuple[int, int], re.Match[str]]:
    """Index complete expressions so a reading cannot cite just the digits of a signed or scaled value."""
    return {match.span(): match for match in _NUMBER.finditer(text)}


# The only patterns used here parse numeric notation, never attribution,
# direction, modality, chronological order, or the meaning of a sentence.
_NEGATIVE = {"-", "−", "﹣", "－", "–", "—", "minus", "минус", "negative", "отрицательный", "отрицательная", "отрицательное"}
_PLUS = _POSITIVE | {"positive", "положительный", "положительная", "положительное"}


def currency_code(label: str) -> str:
    """Normalize an exact currency symbol or code in a numeric literal."""
    return next((code for code, pattern in _CURRENCIES.items() if re.fullmatch(pattern, label, re.I)), label.casefold())


def _currency(match: re.Match[str], suffix: str) -> str | None:
    codes = {currency_code(match[key]) for key in ("outer", "prefix", "suffix", "outside") if match[key]}
    unit = next(iter(codes), None)
    if len(codes) > 1 or unit == "yen_or_yuan" or (suffix in _CURRENCIES and unit != suffix):
        raise ValueError("ambiguous_semantic_unit")
    if match["unit"]:
        valid = {"rub"} if match["unit"].casefold().startswith("коп") else {"usd", "eur"}
        if unit not in valid or match["scale"]:
            raise ValueError("invalid_minor_unit")
    return unit


def _numeric_body(match: re.Match[str], *, declared_number: bool) -> str | None:
    """Only a declared parameter with a single leading zero disambiguates three decimal places."""
    body = match["body"]
    if declared_number and re.fullmatch(r"0[.,]\d{3}", body):
        return body
    if "$" not in (match["outer"], match["prefix"]):
        return _mantissa(body, True)
    if not re.fullmatch(r"(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?", body):
        return None
    return body.replace(",", "")


def check_number(text: str, claim: dict, evidence: str, numbers: dict[tuple[int, int], re.Match[str]], suffix: str) -> str | None:
    """Compare one complete signed expression to a JSON number without float arithmetic."""
    value = claim["value"]
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise ValueError("invalid_semantic_number")
    start, end = claim["span"]
    match = numbers.get((start, end))
    # A sign on a separate line has its own fragment and must be cited too.
    if match is None and evidence:
        left, right = claim["evidence"]["span"]
        if left < right <= start and not text[right:start].strip():
            match = numbers.get((left, end))
            if match and match.start("body") == start and evidence.casefold() in _NEGATIVE | _PLUS:
                start, evidence = left, ""
            else:
                match = None
    if match is None:
        raise ValueError("incomplete_semantic_number")
    before, after = text[:start].rstrip(), text[end:].lstrip()
    operators = "+-−﹣﹢－＋–—±≈~<>≤≥/"
    # A parenthesis enclosing the full typed assignment is not an
    # accounting sign on the numeric token. Require the exact field and
    # an independent annotation, never a partial or arithmetical suffix.
    if after.startswith(")") and is_declared_number(claim["field"]):
        prefix, opening, assignment = before.rpartition("(")
        name, equal, rest = assignment.partition("=")
        if (
            opening
            and (not prefix or prefix[-1].isspace())
            and not prefix.rstrip().endswith(tuple(operators + "=(%‰"))
            and equal
            and name.strip() == claim["field"]
            and not rest.strip()
            and (len(after) == 1 or after[1].isspace() or after[1] in ",.;:!?。！？")
        ):
            after = after[1:].lstrip()
    if (
        before.endswith(tuple(operators + "("))
        or after.startswith(tuple(operators + "=)%‰"))
        or (after and after[0].isdecimal())
        or (match[0][0] in "–—" and match[0][1].isspace())
    ):
        raise ValueError("partial_semantic_number")
    currency = _currency(match, suffix)
    if claim["role"] == "amount" and not currency and after and after[0].isalpha():
        # A bare number followed immediately by an unrecognised unit cannot
        # establish a monetary value. Punctuation separates a new statement.
        raise ValueError("unknown_semantic_unit")
    if claim["role"] != "amount" and (currency or match["scale"] or match["unit"]):
        raise ValueError("unexpected_parameter_unit")
    signs = [match[k].casefold() for k in ("sign", "inner") if match[k]]
    if len(signs) > 1 or signs and match["open"]:
        raise ValueError("conflicting_semantic_signs")
    if evidence.casefold() in _NEGATIVE | _PLUS:
        signs.append(evidence.casefold())
    polarity = {s in _NEGATIVE for s in signs}
    if match["open"]:
        polarity.add(True)
    if len(polarity) > 1:
        raise ValueError("conflicting_semantic_signs")
    declared_number = is_declared_number(claim["field"])
    if declared_number and type(value) is float and value.is_integer() and int(value) != Decimal(str(value)):
        # A rounded JSON float must not stand in for a different large integer.
        raise ValueError("semantic_number_mismatch")
    body = _numeric_body(match, declared_number=declared_number)
    if body and match["minor"]:
        body = _minor_units(body, match["minor"])
    power = next((p for p, pattern in _SCALES.items() if match["scale"] and re.fullmatch(pattern, match["scale"], re.I)), 0)
    if match["unit"] and not match["minor"]:
        power = -2
    if not body or not _same_value(value, ("-" if True in polarity else "") + body, power):
        raise ValueError("semantic_number_mismatch")
    return currency
