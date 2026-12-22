"""Scalar validation shared by beacon metadata and observation bindings."""

import math


def label(value: object) -> str:
    """Normalize one bounded beacon label."""
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise ValueError("invalid_beacon_label")
    normalized = " ".join(value.casefold().split())
    if len(normalized) > 240:
        raise ValueError("invalid_beacon_label")
    return normalized


def labels(value: object) -> list[str]:
    """Normalize and deduplicate a bounded list of labels."""
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError("invalid_beacon_labels")
    return sorted({label(item) for item in value})


def primitive(value: object) -> bool:
    """Accept JSON scalars with finite numeric values."""
    return value is None or type(value) in (str, bool, int) or type(value) is float and math.isfinite(value)
