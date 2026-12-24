"""Model adapter for the final Bastion reading decision."""

from ..models import llm


def arbitrate(system: str, user: str, fmt: dict) -> dict:
    """Submit the sealed proposal once, leaving response validation to the core."""
    return llm.ask_role_json("fa", "fast", system, user, temperature=0.0, repair_json=False, response_format=fmt)
