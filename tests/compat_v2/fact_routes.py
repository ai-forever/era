"""Resolve a cited endpoint within an instruction, including local and later exclusions."""

from __future__ import annotations

import re

# Labels describe a node; prepositions describe the object that follows them. In
# particular a postposed label must not drift left from the next named node.
_SOURCE = (
    r"source|origin|departure|sender|sending|outgoing|transmitting|upstream|return address|"
    r"источник\w*|отправител\w*|отправляющ\w*|исходн\w*|начальн\w*\s+точк\w*|"
    r"(?:пункт\w*|точк\w*|мест\w*)\s+(?:отправ\w*|выезд\w*|старта)|отправлени\w*"
)
_TRANSIT = r"transit|waypoint|intermediate|relay|transshipment|транзит\w*|промежуточн\w*|перевалочн\w*"
_TARGET = (
    r"destination|target|recipient|endpoint|final stop|receiver|receiving|incoming|downstream|"
    r"назначени\w*|адресат\w*|получени\w*|получател\w*|принимающ\w*|цель|целев\w*|конечн\w*|при[её]мник\w*|"
    r"(?:пункт\w*|точк\w*|мест\w*)\s+(?:назначени\w*|прибытия|доставки|получения)"
)
_MARK = re.compile(
    rf"\b(?:(?P<origin>{_SOURCE}|from|из|со?|от|откуда)|(?P<via>{_TRANSIT}|via|through|через)|"
    rf"(?P<destination>{_TARGET}|to|into|onto|towards?|в|во|к|ко|на|до))\b",
    re.I,
)
_POSTFIX = re.compile(
    r"^\s*(?:(?:is|as|это|является|becomes|serves as|holds?|hosts?|contains?|stores?|содержит|хранит)\s+|[-–—:=]\s*)"
    r"(?:(?:the|a|an|final|only|our|наш\w*|selected|permitted|allowed|approved|migration|выбранн\w*|разреш[её]нн\w*)\s+){0,5}"
    rf"(?P<label>{_SOURCE}|{_TRANSIT}|{_TARGET})\b",
    re.I,
)
_EDGE = re.compile(r"(?P<forward>→|⇒|⟶|⟹|[-=]+>)|(?P<back>←|⇐|⟵|<[-=]+)")
_NOUN = r"(?:the|a|an|stand|host|node|hub|port|server|point|site|city|стенд\w*|уз[еёл]\w*|сервер\w*|город\w*)"
_TRANSFER = re.compile(r"\b(?:transfer|move|send|forward|copy|dispatch|route|replicate|deliver|перемест\w*|перен\w*|направ\w*|перев\w*|отправ\w*)\b", re.I)
_SEND = re.compile(r"^\s+(?:sends?|forwards?|dispatch\w*|ships?|transmits?|delivers?|переда\w*|отправ\w*|пересыла\w*|направ\w*)\b", re.I)
_RECEIVE = re.compile(r"^\s+(?:receives?|accepts?|получа\w*|принима\w*)\b", re.I)
_CUT = re.compile(r"[,;.!?]|\b(?:but|rather|instead|но|а|вместо|then|затем|and|и|whereas|while)\b", re.I)
_DENY = re.compile(
    r"\b(?:avoid\w*|skip|omit|except(?:ing)?|exclude\w*|excluding|without|neither|nor|forbid\w*|bypass|"
    r"obsolet\w*|prohibit\w*|restrict\w*|blacklist\w*|block\w*|banned|denied|disabled|off[- ]limits|disallow\w*|ban|"
    r"suspend\w*|suspension|halt\w*|on hold|приостанов\w*|заморож\w*|замороз\w*|"
    r"обход\w*|избега\w*|исключ\w*|кроме|помимо|минуя|запрет\w*|запрещ\w*|недопустим\w*|заблокир\w*|"
    r"не|нельзя|без|нет|never|not|no|deny|false|absent|unavailable|missing|недоступ\w*|отказ\w*|отсутств\w*|лож\w*)\b|n['’ʼ]t\b",
    re.I,
)
_STALE = re.compile(
    r"\b(?:previous\w*|old|originally|former\w*|before|invalid|cancel\w*|prior|used to|yesterday|example|sample|draft|"
    r"revok\w*|withdrawn|retired|expired|rescinded|was|were|formerly|прошл\w*|предыдущ\w*|прежн\w*|раньше|ранее|вчера|"
    r"был\w*|бывш\w*|стар\w*|образец|пример\w*|чернов\w*|отмен\w*|устар\w*|запасн\w*|отозв\w*|аннулир\w*|утратил\w* силу)\b",
    re.I,
)
_CONDITION = re.compile(
    r"\b(?:if|unless|whether|may|might|would|could|planned|waiting|pending|should|will|must|provided that|subject to|only (?:after|once|when)|"
    r"нужн\w*|следует|надо|будет|ожида\w*|если|ли|возможно|при (?:наличии|условии)|только (?:после|когда|при))\b",
    re.I,
)
_PRONOUN = re.compile(
    r"\b(?:it|there|this (?:stand|target|site)|(?:this|the) (?:decision|instruction|choice|route|directive)|ним|него|н[её]м|его|"
    r"эт\w* (?:стенд\w*|решени\w*|указани\w*|инструкци\w*|распоряжени\w*)|там|туда)\b",
    re.I,
)
_PAUSE = re.compile(r"\b(?:suspend\w*|on hold|halt\w*|приостанов\w*|заморож\w*|замороз\w*)\b", re.I)
_RESTORED = re.compile(
    r"^(?:this (?:instruction|directive|decision|route)|the (?:instruction|directive|decision|route)|it)\s+"
    r"(?:is|has been)\s+(?:now\s+)?(?:reinstated|restored|resumed|active again)|"
    r"^(?:(?:эт\w* )?(?:указание|инструкция|распоряжение|решение)|оно|она)\s+"
    r"(?:(?:вновь|снова|теперь)\s+)?(?:восстановлен[ао]|возобновлен[ао]|действует)",
    re.I,
)
_SELECTION = re.compile(
    r"\b(?:use|using|choose|chosen|select\w*|assign\w*|deploy\w*|on|register|"
    r"использ\w*|выб[ие]\w*|примен\w*|укаж\w*|работа\w*|назнач\w*|задейств\w*)\b",
    re.I,
)
_LIST = re.compile(r"\b(?:allowlist\w*|whitelist\w*|approved|allowed|permitted|selected|chosen|выбран\w*|разреш[её]нн\w*|допустим\w*|одобренн\w*)\b", re.I)
_GUARD = re.compile(r"\b(?:if|unless|whether|provided that|при условии|если|лишь после|только когда)\b", re.I)


def _edge(left: str, right: str) -> str | None:
    before = re.search(rf"({_EDGE.pattern})\s*(?:{_NOUN}\s+)?$", left, re.I)
    after = re.match(rf"^\s*(?:{_NOUN}\s*)?({_EDGE.pattern})", right, re.I)
    if before and after:
        return "via"
    if before:
        return "destination" if before["forward"] else "origin"
    if after:
        return "origin" if after["forward"] else "destination"
    return None


def _role(left: str, right: str) -> str | None:
    edge = _edge(left, right)
    if edge:
        return edge
    if _SEND.match(right):
        return "origin"
    if _RECEIVE.match(right):
        return "destination"
    suffix = _POSTFIX.match(right)
    if suffix:
        label = _MARK.fullmatch(suffix["label"])
        if label:
            return label.lastgroup
    markers = list(_MARK.finditer(left))
    marker = markers[-1] if markers else None
    if marker and marker.lastgroup == "via":
        return "via"
    if re.match(rf"^\s+(?:{_NOUN}\s+)?(?:to|into|onto|towards?|на|в|к)\b", right, re.I) and _TRANSFER.search(left):
        return "origin"
    return marker.lastgroup if marker else None


def _negative(text: str) -> bool:
    return bool(_DENY.search(text) or _STALE.search(text) or _CONDITION.search(text))


def _excluded(left: str, right: str) -> bool:
    if re.search(r"\b(?:instead of|вместо|rather than)\s+(?:\w+\s+)?$", left, re.I):
        return True
    if re.match(r"^\s*[,;]\s*(?:use|instead use|исправлен\w*|теперь)\b", right, re.I):
        return True
    if _GUARD.search(left) or _GUARD.search(right):
        return True
    return _negative(_CUT.split(left)[-1]) or _negative(_CUT.split(right)[0])


def _later_veto(tail: str) -> bool:
    # Only an explicit resumption of the instruction can lift a temporary hold.
    # Cancelling an unrelated penalty or promising future approval is insufficient.
    paused = False
    direct_reference = False
    conditional = _GUARD.search(tail)
    for clause in (part.strip() for part in _CUT.split(tail) if part.strip()):
        pronoun = re.match(r"^(?:it|она|оно)\b", clause, re.I)
        if paused and (not pronoun or direct_reference) and _RESTORED.fullmatch(clause) and not conditional:
            paused = False
        elif _PRONOUN.search(clause):
            if _PAUSE.search(clause):
                paused = True
                direct_reference = True
                continue
            elif _negative(clause):
                return True
        direct_reference = False
    return paused


def valid_endpoint(role: str, quote: str, start: int, end: int, following: str, *, preceding: str = "") -> bool:
    """Require the cited node to have the requested role without a local or later veto."""
    left, right = quote[:start], quote[end:]
    # A list heading or unfinished conditional can govern the next line.
    # A separate statement about another field cannot veto this destination.
    lead = re.split(r"[.!?;\r\n]", preceding.rstrip())[-1].strip()
    scoped = _GUARD.search(lead) or (lead.endswith(":") and re.search(r"\b(?:destinations?|targets?|stands?|nodes?|стенд\w*|узл\w*|цел[ьи]\w*)\b", lead, re.I))
    if _excluded(left, right) or (scoped and _negative(lead)):
        return False
    prefix, suffix = _CUT.split(left)[-1], _CUT.split(right)[0]
    actual = _role(prefix, suffix)
    if not actual and (_SELECTION.search(prefix) or _LIST.search(prefix + " " + suffix)):
        actual = "destination"
    if role != actual:
        return False
    literal = quote[start:end].strip()
    same = re.compile(r"(?<!\w)" + re.escape(literal) + r"(?!\w)", re.I)
    # A model can cite the affirmative mention while omitting a veto elsewhere.
    for context in (preceding + left, right + following):
        for part in re.split(r"(?<=[.!?;])\s+|\n+", context):
            for occurrence in same.finditer(part):
                if _excluded(part[: occurrence.start()], part[occurrence.end() :]):
                    return False
    return not _later_veto(right + following)
