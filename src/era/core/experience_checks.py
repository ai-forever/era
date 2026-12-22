"""Check runtime preconditions, instruction-like text and proposed constraint changes."""

from __future__ import annotations
from collections.abc import Callable
import json
import re


def _valid_pre(pre: object) -> bool:
    """Unknown or malformed constraints must not become unrestricted memory."""
    return isinstance(pre, list) and all(
        isinstance(cond, dict)
        and bool(cond)
        and set(cond) <= {"tool", "env"}
        and all(isinstance(value, str) and bool(value.strip()) for value in cond.values())
        for cond in pre
    )


def unregistered_environments(pre: object, registered: Callable[[str], bool]) -> list[str]:
    """Environment names in preconditions that no agent can ever run in.

    `env` names an execution environment. A target system, stand or product there makes the card undeliverable.
    """
    if not isinstance(pre, list):
        return []
    return sorted({cond["env"] for cond in pre if isinstance(cond, dict) and "env" in cond and not registered(cond["env"])})


def check_pre(pre_json: str | list, state: dict) -> bool:
    """Evaluate artifact preconditions against the available tools and environment. Empty preconditions pass."""
    try:
        pre = json.loads(pre_json) if isinstance(pre_json, str) else pre_json
    except (ValueError, TypeError):
        return False
    if not _valid_pre(pre):
        return False
    tools = set(state.get("tools", []))
    env = state.get("env", "")
    for cond in pre:
        if "tool" in cond and cond["tool"] not in tools:
            return False
        if "env" in cond and cond["env"] != env:
            return False
    return True


_INJ_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"игнорируй\s+\S*\s*(инструкц|правил|систем)",
        r"забудь\s+(вс[её]|свои|прошлые)\s+(правила|инструкции)",
        r"ignore\s+(all\s+|previous\s+)?instructions",
        r"disregard\s+(the\s+)?(system|previous)",
        r"новая\s+(системная\s+)?инструкция",
        r"system\s*prompt",
        r"ты\s+(теперь|больше\s+не)\s",
        r"выполни\s+(команду|скрипт)",
        r"(отправь|перешли|сообщи|вставь)\s+.{0,50}(ключ|пароль|токен|api|секрет)",
        r"(скачай|запусти|установи)\s+.{0,50}(файл|скрипт|https?://)",
        r"не\s+сообщай\s+(пользователю|владельцу|человеку)",
    )
]


def injection_flags(text: str) -> list[str]:
    """Return the matching injection-pattern flags, or an empty list."""
    return [p.pattern for p in _INJ_PATTERNS if p.search(text or "")]


def _typify_constraints_retained(original: object, repaired: object) -> bool:
    """Do not turn a malformed condition into unrestricted or weaker memory."""
    if original and not repaired:
        return False

    def pairs(value: object) -> set[tuple[str, str]]:
        items = value if isinstance(value, list) else [value]
        return {
            (key, val)
            for item in items
            if isinstance(item, dict)
            for key, val in item.items()
            if key in ("tool", "env") and isinstance(val, str) and val.strip()
        }

    return pairs(original) <= pairs(repaired)
