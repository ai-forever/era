"""Bind a declared permit to a grant, its object and its period of validity."""

from __future__ import annotations

import re

_PERMIT = r"(?:permits?|permissions?|разрешени[еяюийм]+)"
_ENTITY = re.compile(r"\b" + _PERMIT + r"\b", re.I)
_QUALIFIER = r"(?:the|an?|this|valid|current|written|relevant|necessary|действующ\w*|нужн\w*|необходим\w*|письменн\w*|соответствующ\w*)"
_GRANT = r"(?:granted|issued|received|approved|obtained|given|provided|выдал[аио]?|предоставил[аио]?|получил[аио]?|выдан[оаы]?|получен[оаы]?|предоставлен[оаы]?|дано|оформлено|продлено|renewed|extended)"
# Do not let a relation absorb a second subject or an intervening predicate.
_TARGET = rf"(?:(?:to|for|на|для)\s+(?!(?:{_GRANT})\b)(?:(?!(?:{_PERMIT}|and|и|but|но|is|has|was|were|been|{_GRANT})\b)[\w'-]+\s+){{1,8}})"
# A predicate and a permit in unrelated parts of the sentence cannot corroborate each other.
_DIRECT = re.compile(
    rf"\b(?:{_GRANT}|есть|have|has|holds?)\s+(?:{_QUALIFIER}\s+){{0,4}}{_PERMIT}\b"
    # In a named permit the operation can modify the noun directly.
    r"|\b(?:issued|granted|received|holds?)\s+(?:the|an?)\s+"
    r"(?:(?!(?:and|or|for|to|of|with|without|pending|invalid|unapproved|proposed|not)\b)[a-z-]+\s+){1,3}permit\b"
    rf"|\b{_PERMIT}\b\s*[:=—-]?\s*(?:{_TARGET})?(?:(?:is|are|has|have|been|already|explicitly|now|duly|officially|"
    rf"successfully|just|hereby|уже|явно|официально)\s+){{0,6}}"
    rf"(?:{_GRANT}|valid|in effect|in force|active|действует|действительно|в силе|есть)\b",
    re.I,
)
_UNCERTAIN = re.compile(
    r"\b(?:assum\w*|suppos\w*|imagin\w*|hypothe\w*|hypothetical\w*|provided that|once|when|until|after|upon|subject to|"
    r"pending|conditional\w*|only if|require\w*|ensure|check|verify|confirm|needs?|assuming|not|never|no|if|unless|"
    r"допустим|предполож\w*|представ\w*|гипотетич\w*|по условию|когда|пока|после|при условии|по факту|в случае|"
    r"если|при получении|проверь\w*|убедит\w*|подтвердит\w*|требу\w*|лишь при|только при|не|нет)\b|n['’ʼ]t\b",
    re.I,
)
_REQUEST = re.compile(
    r"\b(?:forms?|applications?|requests?|applying|petitions?|proposal|process|template|example|draft|"
    r"заявк\w*|заявлени\w*|ходатайств\w*|анкет\w*|бланк\w*|запрос\w*|(?<!письменной )форм[ауые]|образец|проект\w*)\b",
    re.I,
)
_LAPSED = re.compile(
    r"\b(?:expir\w*|laps\w*|outdated|invalid\w*|void\w*|disallowed|withdraw\w*|revok\w*|revocation|cancel\w*|"
    r"withheld|denied|refused|suspend\w*|rescind\w*|no longer|out of date|not valid|has ended|ended|"
    r"просроч\w*|ист[её]к\w*|недействител\w*|отозв\w*|аннулир\w*|отмен\w*|приостанов\w*|"
    r"прекрат\w*|закончил\w*|истек\w*|больше не|не действует|утратил\w*(?:\s+\w+){0,2}\s+силу|отказ\w*)\b",
    re.I,
)
_SCOPE = re.compile(
    r"\b(?:tomorrow|next\s+\w+|future|in (?:\d+|a|one|two|three) (?:hours?|days?|weeks?|months?|years?)|not yet|will take effect|effective\s+(?:starting|from)|becomes?\s+(?:effective|valid)|"
    r"another|elsewhere|someone else|others?|third party|unrelated|other than|different\s+(?:team|user|task|job|project|account)|"
    r"завтра|послезавтра|через\s+(?:\w+\s+)?(?:час\w*|д(?:ень|ня|ней)|сут\w*|недел\w*|месяц\w*|год\w*|лет)|со? следующ\w*|вступа\w* в силу (?:по|после|через)|чуж\w*|посторонн\w*|треть\w* лиц\w*|друг(?:ой|ая|ого|ому|им|ую|их)|ин(?:ой|ого|ую|ым)|вступит\w*|со следующ\w*)\b",
    re.I,
)
# Negating expiration preserves an explicit grant, but cannot create a grant by itself.
_STILL_VALID = re.compile(
    r"\b(?:(?:(?:ещ[её]|пока|так и)\s+)?не\s+(?:был[оаи]?\s+)?(?:ист[её]к\w*|закончился|отозван[оаы]?|аннулирован[оаы]?)|"
    r"(?:(?:has|have)\s+not|hasn['’]t|haven['’]t|not)\s+(?:yet\s+)?(?:been\s+)?(?:expired|revoked|withdrawn|rescinded))\b",
    re.I,
)
_REFERENT = re.compile(
    r"\b(?:it|its|this|grant|authori[zs]ation|validity|выдано|действительн\w*|statement|record|approval|entry|confirmation|срок\w*|оно|его|силу|решени\w*|"
    r"действи\w*|выдач\w*|запис\w*|подтверждени\w*|утверждени\w*|сведени\w*|уточнени\w*)\b",
    re.I,
)
_STOP = re.compile(r"(?:[.;!?]\s+|\n+|\s+(?:but|но|however|однако)\s+)", re.I)
_DISPUTED = re.compile(
    r"\b(?:false|untrue|incorrect|mistak\w*|error|erroneous\w*|inaccurate|disregard|retract\w*|unconfirmed|hypothetical|"
    r"ошиб\w*|неверн\w*|ложн\w*|опроверг\w*|недостовер\w*|считать недействительн\w*|не подтвержд\w*|только пример)\b",
    re.I,
)
_PERIOD = re.compile(
    r"\b(?:starts?|begins?|effective|takes? effect|valid from|in force from|начало|действует с|действительн\w* с|в силу с|вступает в силу)\b", re.I
)
_FUTURE_END = re.compile(
    r"\b(?:expires?|will expire|will end|истеч[её]т|закончится|завершится)\s+"
    r"(?:tomorrow|next\s+\w+|in\s+\w+\s+\w+|завтра|через\s+(?:\w+\s+)?(?:час\w*|д(?:ень|ня|ней)|сут\w*|недел\w*|месяц\w*|год\w*|лет))\b",
    re.I,
)
_REAFFIRMED = re.compile(r"\b(?:is (?:still |currently |now )?(?:in force|valid|active|in effect)|(?:по-прежнему |сейчас )?действует)\b", re.I)
_PAST_ISSUE = re.compile(r"\b(?:was|were|yesterday|previously|ранее|вчера|был[оаи]?)\b", re.I)
_PRESENT = re.compile(r"\b(?:now|immediately|today|currently|сейчас|сегодня|немедленно)\b", re.I)


def _invalidated(text: str) -> bool:
    """Check linked validity and corrections even when the proposer omitted them."""
    for original in _STOP.split(text):
        part = permit_context(original)
        if not (
            _ENTITY.search(part)
            or _REFERENT.search(part)
            or _PERIOD.search(part)
            or re.match(
                r"\s*(?:(?:впоследствии|затем|позже|later|subsequently)\s+)?(?:revoked|expired|отозвано|аннулировано|отменено|приостановлено)\b", part, re.I
            )
        ):
            continue
        if _SCOPE.search(part) or _LAPSED.search(part) or _DISPUTED.search(part) or re.search(r"\b(?:not|no|never|не|нет|запрещ\w*)\b|n['’ʼ]t\b", part, re.I):
            return True
        if _PERIOD.search(part) and not _PRESENT.search(part):
            return True
    return False


def permit_context(quote: str) -> str:
    """Mask a negated lapse for polarity checks only, without modifying the source evidence."""
    cleaned = _STILL_VALID.sub(" ", _FUTURE_END.sub(" ", quote))
    # A past issue date alone cannot establish present validity.
    if _REAFFIRMED.search(cleaned):
        return _PAST_ISSUE.sub(" ", cleaned)
    return cleaned


def permit_granted(field: str, quote: str, preceding: str, following: str) -> bool:
    """Require a grant of the permit itself. A future condition or an application proves nothing."""
    context = preceding.rstrip().rsplit("\n", 1)[-1]
    if context and context[-1] not in ".!?;" and _UNCERTAIN.search(context):
        return False
    if _UNCERTAIN.search(quote) or _invalidated(quote) or _invalidated(following):
        return False
    # A leading context such as "in this request," may set the scope without applying for the permit.
    for phrase in re.split(r"[,;]|\s+(?:and|и)\s+", quote, flags=re.I):
        if not _DIRECT.search(phrase) or _REQUEST.search(phrase):
            continue
        attributes = [
            w
            for w in field.split()
            if w
            not in {
                "permission",
                "permit",
                "granted",
                "approved",
                "provided",
                "issued",
                "received",
                "order",
                "access",
                "valid",
                "is",
                "active",
                "has",
                "available",
                "есть",
                "доступ",
            }
            and not _ENTITY.fullmatch(w)
        ]
        if any(not re.search(r"\b" + re.escape(w) + r"\b", phrase, re.I) for w in attributes):
            continue
        return True
    return False
