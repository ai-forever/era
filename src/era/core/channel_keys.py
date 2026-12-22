"""Functional delivery channels selected by the readers, with grounded source names."""

from __future__ import annotations

from .situation_fragments import TaskFragments, literal_positions, valid_constraint_span
from .situation_schema import SituationEncodingError

PREFIX = "channel:v1:"


def _label(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or max(len(value), len(value.casefold())) > 240:
        raise SituationEncodingError("invalid_channel_label")
    return " ".join(value.casefold().split())


def channel_key(item: dict) -> str:
    """Keep polarity in the key. A channel must occur as a name in the exact quoted constraint."""
    name = _label(item.get("channel"))
    quote = _label(item.get("constraint"))
    mode = item.get("mode")
    if mode not in ("required", "forbidden") or len(name) > 120 or not any(c.isalnum() for c in name) or not name.isprintable():
        raise SituationEncodingError("invalid_channel_identity")
    if len(literal_positions(name, quote)) != 1 or quote.startswith(PREFIX):
        raise SituationEncodingError("channel_name_not_grounded")
    return f"{PREFIX}{mode}:{name}"


def publication_channels(rows: object, saved: object) -> tuple[list, list[dict]]:
    """Convert typed publication constraints once. Previously admitted addresses remain untouched."""
    if not isinstance(rows, list) or len(rows) > 64:
        raise ValueError("invalid_beacon_labels")
    fresh = [x for x in rows if isinstance(x, dict)]
    if saved is not None and (fresh or not isinstance(saved, list) or not 1 <= len(saved) <= len(rows)):
        raise ValueError("invalid_channel_metadata")
    labels = [x for x in rows if not isinstance(x, dict)]
    records = {}
    for row in fresh or saved or []:
        if not isinstance(row, dict) or set(row) != {"constraint", "mode", "channel"}:
            raise ValueError("invalid_channel_metadata")
        key = channel_key(row)
        if key in records or (key in labels) != bool(saved):
            raise ValueError("inconsistent_channel_metadata")
        records[key] = dict(row)
    if fresh:
        labels.extend(records)
    return labels, [records[key] for key in sorted(records)]


def _anchor(row: dict) -> tuple:
    # Compute offsets on original Unicode text, not on its whitespace- or case-normalized spelling.
    start = row["match_start"]
    a, b = start - row["start"], row["match_end"] - row["start"]
    positions = literal_positions(row["channel"], row["source_quote"][a:b])
    if len(positions) != 1:
        raise SituationEncodingError("channel_occurrence_required")
    begin, end = positions[0]
    return channel_key(row), row.get("action_fragment_id", row["fragment_id"]), row["fragment_id"], start + begin, start + end


def project_channels(
    rows: list[dict], claims: list[dict], action: dict, parts: list[dict], fragments: TaskFragments
) -> tuple[list[dict], list[str], list[dict]]:
    """Keep distinct source and action references. Never combine obligations across actions."""
    channels = {(_label(item["constraint"]), item["fragment_id"].split("@")[0]): item for item in rows if "channel" in item}
    if any("channel" not in r and any(x[0] == _label(r["constraint"]) for x in channels) for r in rows):
        raise SituationEncodingError("inconsistent_channel_metadata")
    ordinary = []
    primary = []
    details = []
    mapped: dict[tuple[str, str], str] = {}
    for claim in claims:
        label = claim["constraint"]
        row = channels.get((label, claim["fragment_id"]))
        if not row:
            if label.startswith(PREFIX):
                raise SituationEncodingError("channel_requires_evidence")
            ordinary.append(claim)
            primary.append(label)
            continue
        name = _label(row["channel"])
        ref = row.get("action_fragment_id", claim["fragment_id"])
        owners = [p for p in parts if label in p["constraints"] and p["fragment_id"] == ref]
        # Older dual responses have no explicit link. Only a complete, adjacent
        # method clause may modify the sole primary action, not an extracted word.
        modifier = name != label and fragments.standalone_modifier(action["fragment_id"], claim)
        if not owners and "action_fragment_id" not in row and modifier and not parts:
            ref = action["fragment_id"]
        if not owners and ref != action["fragment_id"]:
            raise SituationEncodingError("channel_outside_action")
        witness = {**claim, "channel": name, "mode": row["mode"], "action_fragment_id": ref}
        key = _anchor(witness)[0]
        if (label, ref) in mapped or any(k == key and r == ref for (_, r), k in mapped.items()):
            raise SituationEncodingError("duplicate_channel_key")
        mapped[label, ref] = key
        details.append(witness)
        same = any(p["goal"] == action["goal"] and p["relation"] == action["relation"] for p in owners)
        if not owners or (same and (ref == action["fragment_id"] or modifier and len(parts) == 1 and len(channels) == 1)):
            primary.append(key)
    for part in parts:
        part["constraints"] = sorted(mapped.get((x, part["fragment_id"]), x) for x in part["constraints"])
    return ordinary, sorted(primary), sorted(details, key=_anchor)


def compare_channels(left: list[dict], right: list[dict]) -> list[dict]:
    """Require the same polarity, identity and source occurrence even when phrase boundaries differ."""
    if list(map(_anchor, left)) != list(map(_anchor, right)):
        raise SituationEncodingError("independent_readings_disagree")
    return [dict(key=channel_key(a), fa=a, verifier=b) for a, b in zip(left, right, strict=True)]


def validate_channels(result: dict, proof: dict, channels: object) -> None:
    """Recheck both source spans and bindings when reopening a recorded task."""
    if not isinstance(channels, list) or not 1 <= len(channels) <= 64:
        raise SituationEncodingError("invalid_channel_evidence")
    action = proof["review"]["action"]
    seen = set()
    for row in channels:
        if not isinstance(row, dict) or set(row) != {"key", "fa", "verifier"}:
            raise SituationEncodingError("invalid_channel_pair")
        for side in ("fa", "verifier"):
            item = row[side]
            if not isinstance(item, dict) or not valid_constraint_span(item, proof) or channel_key(item) != row["key"]:
                raise SituationEncodingError("invalid_channel_source")
        key, reference, *_ = _anchor(row["fa"])
        if (key, reference) in seen or _anchor(row["fa"]) != _anchor(row["verifier"]):
            raise SituationEncodingError("invalid_channel_agreement")
        seen.add((key, reference))
        if not any(
            key in p["constraints"] and reference == p["fragment_id"] for p in [dict(action, constraints=result["constraints"]), *result["subquestions"]]
        ):
            raise SituationEncodingError("invalid_channel_binding")


def literal_address(situation: dict) -> set[str] | None:
    """Offer exact old wording only when both readers attest the same required phrase at the same offsets."""
    result = set(situation["constraints"])
    review = situation.get("encoding_evidence", {}).get("review", {})
    changed = False
    for row in review.get("channels", []):
        if (
            row["key"] in result
            and row["fa"] == row["verifier"]
            and row["fa"]["mode"] == "required"
            and row["fa"].get("action_fragment_id", row["fa"]["fragment_id"]) == situation.get("fragment_id", review["action"]["fragment_id"])
        ):
            result.remove(row["key"])
            result.add(row["fa"]["constraint"])
            changed = True
    return result if changed else None
