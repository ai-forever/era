"""A card's `env` precondition must name an execution environment, never a target system."""

from __future__ import annotations

from era.core.experience_checks import check_pre, unregistered_environments

REGISTERED = {"standalone-terminal"}


def _known(name: str) -> bool:
    return name in REGISTERED


def test_registered_environment_is_accepted() -> None:
    assert unregistered_environments([{"env": "standalone-terminal"}, {"tool": "files_read"}], _known) == []


def test_target_system_is_reported() -> None:
    assert unregistered_environments([{"env": "Stand A"}, {"env": "standalone-terminal"}, {"env": "Stand A"}], _known) == ["Stand A"]


def test_non_list_has_no_environments() -> None:
    assert unregistered_environments(None, _known) == [] and unregistered_environments([], _known) == []


def test_such_a_card_could_never_be_delivered() -> None:
    assert check_pre([{"env": "Stand A"}], {"tools": [], "env": "standalone-terminal"}) is False
    assert check_pre([{"env": "standalone-terminal"}], {"tools": [], "env": "standalone-terminal"}) is True
