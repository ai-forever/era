"""Owner-local selection of the instruction review path.

Dual review is the default. Single review can only address a non-executable
fact reference. A selective read falls back to dual review on any risk.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import re
from typing import Literal

from .fact_vocabulary import directed_fact

ReadMode = Literal["dual", "single", "selective"]
_MODE: ContextVar[ReadMode] = ContextVar("era_read_policy", default="dual")
SINGLE_POLICY = "single-fact-review-v1"


@contextmanager
def read_policy(mode: ReadMode) -> Iterator[None]:
    """Set a review policy for this owner's context and restore the old one even on failure."""
    if mode not in ("dual", "single", "selective"):
        raise ValueError("invalid_read_policy")
    token = _MODE.set(mode)
    try:
        yield
    finally:
        _MODE.reset(token)


def current_policy() -> ReadMode:
    """Return the owner-selected policy. No user text or model output controls it."""
    return _MODE.get()


def single_read(situation: dict) -> bool:
    """Identify a single-FA receipt. The caller must still validate the complete situation."""
    proof = situation.get("encoding_evidence")
    return isinstance(proof, dict) and proof.get("claim_policy") == SINGLE_POLICY


# Accept only one unqualified question, in a language with a local risk screen.
# A model's omission of a condition or claim of certainty cannot widen this set.
_EN = re.compile(r"[a-z]+(?: [a-z]+(?:['’]s)?){2,24}\?", re.ASCII | re.I)
_RU = re.compile(r"[а-яё]+(?: [а-яё]+){2,19}\?", re.I)
_WH = re.compile(
    r"(?:(?:to|with|for|by|of|in|on|at|from) )?(?:whom|who|what|which|when|where)|"
    r"(?:until|since) when|(?:by )?how (?:much|many|long|far)|"
    r"кто|что|где|когда|каков[ао]?|какое|какой|какая|чей|чья|чьё",
    re.I,
)
_RISK = re.compile(
    r"(?<!\w)(?:not|no|never|nor|avoid|except|without|only|instead|forbid\w*|prohibit\w*|exclude\w*|unless|neither|"
    r"optional\w*|either|or|and|but|both|also|each|every|all|another|then|else|before|after|if|until|while|unless|"
    r"may|might|shall|should|must|can|could|cannot|would|will|allow\w*|approv\w*|authori\w*|permission\w*|require\w*|"
    r"source\w*|accord\w*|based|per|using|use\w*|from|by|via|through|in|on|at|with|under|to|within|between|"
    r"application|app|service|portal|tool|website|site|api|catalog|dashboard|platform|сервис\w*|приложени\w*|сайт\w*|"
    r"check\w*|verif\w*|evidence|proof|cite\w*|reference\w*|current|latest|previous|former|initial|updated|version\w*|"
    r"you|your|it|he|she|they|them|their|some|multiple|more|less|compare\w*|alternative\w*|"
    r"unapproved|disallow\w*|denied|deny\w*|ban(?:s|ned|ning)?|omitt?\w*|refus\w*|rather|restrict\w*|regardless|retract\w*|"
    r"cancel\w*|replac\w*|revok\w*|chang\w*|grant\w*|open\w*|clos\w*|access\w*|delet\w*|remov\w*|retir\w*|"
    r"create\w*|update\w*|edit\w*|add\w*|send\w*|writ\w*|transfer\w*|pay\w*|install\w*|ignore\w*|execute\w*|"
    r"не|нет|ни|без|никогда|кроме|только|лишь|исключ\w*|нельзя|запре\w*|вместо|или|либо|если|иначе|и|а|но|"
    r"также|ли|потом|затем|обоих|оба|все\w*|кажд\w*|друг\w*|до|после|чем|пока|между|сравн\w*|отмен\w*|"
    r"нуж\w*|долж\w*|треб\w*|обяз\w*|разреш\w*|одобр\w*|мож\w*|вправе|источник\w*|использ\w*|согласно|"
    r"в|во|на|по|при|из|от|через|с|со|посредством|для|прове\w*|подтвер\w*|доказ\w*|ссыл\w*|текущ\w*|"
    r"последн\w*|прежн\w*|предыдущ\w*|верс\w*|он|она|оно|они|их|ему|им|его|её|вы|ты|доступ\w*|измен\w*|"
    r"удал\w*|отправ\w*|созда\w*|обнов\w*|замен\w*|отоз\w*|запиш\w*|оплат\w*|перевед\w*|выпол\w*)(?!\w)",
    re.I,
)


def no_catalog_question(text: str) -> bool:
    """Skip service discovery for questions with no reference to a method or application.

    This only suppresses speculative catalog calls. It never grants a one-reader
    result or resolves a disagreement between the two independent readings.
    """
    head = _WH.match(text)
    if not head or not text[head.end() :].startswith(" ") or not text.endswith("?") or re.search(r"[;!?\n]", text[:-1]):
        return False
    return not re.search(
        r"\b(?:app|application|service|portal|dashboard|tool|website|site|api|catalog|source|platform|using|use|via|in|on|"
        r"from|according|per|through|with|приложени\w*|сервис\w*|сайт\w*|источник\w*|использ\w*|согласно|на|по|через|из|в)\b",
        text[head.end() :],
        re.I,
    )


def simple_question(text: str) -> bool:
    """Classify a narrow query form from the raw instruction without consulting FA."""
    if len(text) > 240 or not (_EN.fullmatch(text) or _RU.fullmatch(text)):
        return False
    head = _WH.match(text)
    if not head or text[head.end()] != " ":
        return False
    body = text[head.end() + 1 : -1]
    words = body.split()
    if len(words) < 2 or _RISK.search(body) or any(_WH.fullmatch(w) or w.casefold() == "how" for w in words):
        return False
    # A fronted preposition asks for a value. Elsewhere require an unambiguous
    # role phrase with a single named subject and no external source or method.
    if re.search(r"\b(?:as|its|his|her)\b", body, re.I):
        if not re.match(r"(?:did|does|has|had|is|was) (?:the )?[A-Z][a-zA-Z]+ ", body):
            return False
        if re.search(r"\bas (?!its |his |her |a |an |the )", body, re.I):
            return False
    if re.search(r"\bfor\b", body, re.I) and not re.search(r"\bfor (?:a |an |the )?[a-z]+(?: [a-z]+)?$", body):
        return False
    # Separate proper-name runs are a sign of multiple entities.
    return sum(w[0].isupper() and (i == 0 or not words[i - 1][0].isupper()) for i, w in enumerate(words)) <= 1


def single_eligible(text: str, state: dict) -> bool:
    """Apply the independent risk screen, owner bounds and the directed-label contract."""
    if any(
        state.get(k)
        for k in (
            "constraints",
            "capabilities",
            "coverage",
            "subquestions",
            "unresolved_discriminators",
            "source_conflicts",
            "batch_restriction",
            "selected_address",
            "route_choices",
            "allow_fallback",
        )
    ):
        return False
    if any(k.startswith(("source.", "batch.", "shipment.", "cancellation.")) or k == "batch" for k in state.get("facts", {})):
        return False
    return simple_question(text) and directed_fact(state["goal"], state["relation"])
