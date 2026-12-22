"""Import of exact owner-reviewed memory materials with their pinned provenance."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import time
import sys

from ..experience.memory_readiness import MAX_MEMORY_BYTES, inspect_memory, strict_json
from ..foundation.runtime_io import external_path, io_path as _io_path, write_new_json as _write_new, is_sha256, publish_new_file
from .terminal_profile import _sha, load_config

IMPORT_SCHEMA = "era-terminal-memory-import-v1"


_IMPORT_FILES = ("materials.json", "source.json", "review.json")
_IMPORT_RECEIPT = "import-receipt.json"


def _import_regular(path: Path) -> os.stat_result:
    info = path.lstat()
    reparse = False
    if sys.platform == "win32":
        reparse = bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if not stat.S_ISREG(info.st_mode) or reparse:
        raise ValueError("conflicting_existing_import")
    return info


def _import_file_matches(path: Path, raw: bytes, *, independent: bool = False) -> bool:
    # NTFS may expose the destination name while the winning rename still owns
    # a delete-access handle. The Windows CRT reader cannot coexist with it.
    attempt = 0
    while True:
        try:
            info = _import_regular(path)
            if info.st_size != len(raw):
                return False
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if independent and (opened.st_nlink != 1 or not os.path.samestat(opened, info)):
                    return False
                return stream.read(len(raw) + 1) == raw
        except PermissionError as exc:
            # CRT open reports a sharing violation as EACCES without a winerror.
            if os.name != "nt" or attempt == 6 or getattr(exc, "winerror", None) not in (None, 32, 33):
                raise
            time.sleep(0.005 * 2**attempt)
            attempt += 1


def _finish_existing_import(destination: Path, raws: list[bytes], receipt: dict) -> None:
    external_path(destination)
    destination = _io_path(destination)
    names = {entry.name for entry in destination.iterdir()}
    if _IMPORT_RECEIPT not in names or any(name not in names for name in _IMPORT_FILES):
        raise ValueError("conflicting_existing_import")
    if not all(_import_file_matches(destination / name, raw, independent=True) for name, raw in zip(_IMPORT_FILES, raws)):
        raise ValueError("conflicting_existing_import")
    target = destination / _IMPORT_RECEIPT
    if _import_regular(target).st_size > MAX_MEMORY_BYTES:
        raise ValueError("conflicting_existing_import")
    existing = strict_json(target.read_text("utf-8"))
    if not isinstance(existing, dict) or set(existing) != set(receipt):
        raise ValueError("conflicting_existing_import")
    recorded_at = existing.pop("imported_at")
    if type(recorded_at) not in (float, int) or not 0 <= recorded_at < float("inf"):
        raise ValueError("conflicting_existing_import")
    expected = {k: v for k, v in receipt.items() if k != "imported_at"}
    original = inspect_memory(destination / "materials.json", receipt["namespace"], expected_sha256=receipt["memory_sha256"], now=recorded_at, allow_empty=True)
    if not original["ready"]:
        raise ValueError("conflicting_existing_import")
    expected["counts"] = original["counts"]
    if json.dumps(existing, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("conflicting_existing_import")


def import_memory(
    config_path: str | Path, input_path: str | Path, source_path: str | Path, review_path: str | Path, expected_sha256: str, *, now: float | None = None
) -> dict:
    """Import exact owner-reviewed materials and their pinned provenance.

    This command does not create admission or edit any card. The expected
    artifact hash is explicitly supplied by the owner. New config is returned;
    the previous config and all memory revisions remain byte-for-byte intact.
    """
    config = load_config(config_path)
    paths = [Path(p).expanduser().resolve() for p in (input_path, source_path, review_path)]
    from ..foundation.runtime_io import read_bounded

    raws = []
    for path in paths:
        with _io_path(path).open("rb") as stream:
            raw = read_bounded(stream, MAX_MEMORY_BYTES, "memory_import_input_too_large")
        raws.append(raw)
    if not is_sha256(expected_sha256) or _sha(raws[0]) != expected_sha256:
        raise ValueError("memory_hash_mismatch")
    materials, source, review = [strict_json(raw.decode("utf-8-sig")) for raw in raws]
    if not isinstance(materials, dict) or not isinstance(source, dict) or not isinstance(review, dict):
        raise ValueError("invalid_pinned_import")
    withdrawal = source.get("withdrawal")
    if withdrawal is not None and (
        not isinstance(withdrawal, dict)
        or not is_sha256(withdrawal.get("previous_sha256"))
        or not isinstance(withdrawal.get("reason"), str)
        or not withdrawal["reason"].strip()
        or source.get("cards") != []
    ):
        raise ValueError("invalid_withdrawal")
    status = inspect_memory(
        paths[0], config["namespace"], now=now, allow_empty=config["allow_empty_memory"] or bool(withdrawal), expected_sha256=expected_sha256
    )
    if not status["ready"] and not (status["state"] == "expired" and _io_path(Path(config["data_root"]) / "memory" / expected_sha256).is_dir()):
        raise ValueError("memory_not_ready:" + status["state"] + ":" + status["reason"])
    from ..core.card_contract import beacon_of, create_reviewed_version, digest

    if (
        source.get("schema") != "era-card-export-v1"
        or review.get("schema") != "era-query-card-review-manifest-v2"
        or materials["source"]["sha256"] != _sha(raws[1])
        or review.get("source_sha256") != _sha(raws[1])
        or materials["source"]["snapshot_id"] != source.get("snapshot_id")
        or materials["review_manifest_sha256"] != digest(review)
        or materials["revision"] != review.get("revision")
        or materials["reviewer"] != review.get("reviewer")
        or materials["source_eligible_versions"] != review.get("eligible_versions")
    ):
        raise ValueError("import_provenance_mismatch")
    source_cards = source.get("cards")
    if not isinstance(source_cards, list) or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in source_cards):
        raise ValueError("invalid_pinned_card_export")
    source_by_id = {row["id"]: row for row in source_cards}
    if len(source_by_id) != len(source_cards):
        raise ValueError("duplicate_source_identity")
    if set(source_by_id) != {row["id"] for row in materials["cards"] + materials["held_for_review"]}:
        raise ValueError("import_source_population_mismatch")
    reviews = review.get("reviews")
    if not isinstance(reviews, list) or any(not isinstance(row, dict) or row.get("id") not in source_by_id for row in reviews):
        raise ValueError("invalid_source_reviews")
    review_by_id = {row["id"]: row for row in reviews}
    if len(review_by_id) != len(reviews):
        raise ValueError("duplicate_source_review")
    for held in materials["held_for_review"]:
        original = source_by_id[held["id"]]
        if held["source_sha256"] != digest(original) or held["version"] != original["version"]:
            raise ValueError("import_held_source_mismatch")
    for card in materials["cards"]:
        if card["id"] not in source_by_id or digest(source_by_id[card["id"]]) != card["catalog_admission"]["source_card_sha256"]:
            raise ValueError("import_source_card_mismatch")
        original, decision = source_by_id[card["id"]], review_by_id.get(card["id"], {})
        if (
            decision.get("disposition") != "migrate"
            or decision.get("source_version") != original["version"]
            or decision.get("source_sha256") != digest(original)
            or decision.get("admission") != card["catalog_admission"]["evidence"]
        ):
            raise ValueError("import_admission_review_mismatch")
        expected = create_reviewed_version(
            original,
            conditions=decision["conditions"],
            relevance=decision["relevance"],
            reviewer=review["reviewer"],
            rationale=decision["rationale"],
            freeform_disposition=decision.get("freeform_disposition", "formalized"),
        )
        updates = decision.get("dependency_versions", {})
        if updates != card["catalog_admission"]["dependency_version_review"]:
            raise ValueError("import_dependency_review_mismatch")
        if updates:
            metadata = beacon_of(expected)
            dependencies = [*metadata.get("dependencies", []), *expected.get("dependencies", [])]
            for identity, change in updates.items():
                matching = [row for row in dependencies if row.get("artifact_id") == identity]
                if not matching or any(row.get("version") != change["from"] for row in matching):
                    raise ValueError("import_dependency_source_mismatch")
                for row in matching:
                    row["version"] = change["to"]
            if "beacon" in expected:
                expected["beacon"] = metadata
            elif "beacon_json" in expected:
                expected["beacon_json"] = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
        expected.update(
            accepted=True,
            provenance_valid=True,
            rights_valid=True,
            cohort_valid=True,
            source_valid=True,
            validity_valid=True,
            eligible=True,
            catalog_admission=card["catalog_admission"],
        )
        if digest(expected) != digest(card):
            raise ValueError("import_reviewed_material_changed")
    root = external_path(config["data_root"])
    destination = root / "memory" / expected_sha256
    external_path(destination)
    receipt = {
        "schema": IMPORT_SCHEMA,
        "memory_sha256": expected_sha256,
        "source_sha256": _sha(raws[1]),
        "review_file_sha256": _sha(raws[2]),
        "review_manifest_sha256": digest(review),
        "revision": status["revision"],
        "namespace": config["namespace"],
        "counts": status["counts"],
        "imported_at": time.time() if now is None else now,
        "previous_config": str(Path(config_path).resolve()),
    }
    import tempfile

    # Keep ordinary paths in configurations and receipts.
    # Use the native I/O spelling for staging, atomic placement and cleanup.
    destination_io = _io_path(destination)
    destination_io.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination_io.parent, prefix=".import-") as folder:
        staged = Path(folder) / "revision"
        staged.mkdir()
        for name, raw in zip(_IMPORT_FILES, raws):
            with (staged / name).open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        _write_new(staged / _IMPORT_RECEIPT, receipt)
        next_config = root / ("terminal-" + expected_sha256 + ".json")
        next_config_io = _io_path(next_config)
        settings = {**config, "memory_path": str(destination / "materials.json"), "memory_sha256": expected_sha256, "memory_pointer_path": None}
        prepared = Path(folder) / "config.json"
        _write_new(prepared, settings)
        prepared_config = prepared.read_bytes()
        if os.path.lexists(next_config_io) and not _import_file_matches(next_config_io, prepared_config):
            raise ValueError("conflicting_import_configuration")
        # On POSIX rename can replace an existing empty directory. Its contents
        # cannot establish that it belongs to this import.
        if os.path.lexists(destination_io):
            _finish_existing_import(destination, raws, receipt)
        elif not status["ready"]:
            raise ValueError("memory_not_ready:" + status["state"] + ":" + status["reason"])
        else:
            try:
                staged.rename(destination_io)
            except OSError:
                if not destination_io.is_dir():
                    raise
                _finish_existing_import(destination, raws, receipt)
        try:
            publish_new_file(prepared, next_config_io)
        except FileExistsError:
            if not _import_file_matches(next_config_io, prepared_config):
                raise ValueError("conflicting_import_configuration")
    return {
        "status": "imported_not_activated",
        "live_revocations": False,
        "config": str(next_config),
        "receipt": str(destination / "import-receipt.json"),
        "memory": status,
        "paid_calls": 0,
    }
