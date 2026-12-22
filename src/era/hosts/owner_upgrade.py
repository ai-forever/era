"""Offline migration command for a stopped Standalone owner."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from ..foundation.runtime_io import digest, external_path, lock_file, write_json
from ..storage.owner_upgrade import check_or_upgrade
from .owner_stage import source_hash


POSTGRES_UPGRADES: dict[str, str] = {}


def upgrade_matrix() -> dict:
    """Describe direct transitions without opening a profile or connecting to a database."""
    from .._version import __version__

    return {"target": __version__, "postgresql": dict(POSTGRES_UPGRADES), "sqlite_conversion": False}


def _previous_version(previous: Path) -> str:
    versions = re.findall(r'^__version__ = "([^"\n]+)"$', (previous / "_version.py").read_text(encoding="utf8"), re.MULTILINE)
    if len(versions) != 1 or versions[0] not in POSTGRES_UPGRADES:
        raise ValueError("unsupported_previous_release")
    return versions[0]


def _previous_hash(previous: Path) -> str:
    return digest(sorted((p.relative_to(previous).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()) for p in previous.rglob("*.py")))


def _completed_step(prior: object, namespace: str, old: str) -> bool:
    """Only a completed upgrade *to* the bound version may precede a new plan."""
    from ..foundation.runtime_io import is_sha256

    return (
        isinstance(prior, dict)
        and set(prior) == {"namespace", "from", "to", "requests_sha256"}
        and prior["namespace"] == namespace
        and prior["to"] == old
        and is_sha256(prior["from"])
        and prior["from"] != old
        and is_sha256(prior["requests_sha256"])
    )


def upgrade(root: Path, namespace: str, previous_src: Path, deadlines: list[dict], *, apply: bool = False) -> dict:
    """Validate the stopped installation and optionally repin both source markers last."""
    root = external_path(root)
    owner_path = root / "owner-session.json"
    learning = root / "learning"
    marker_path = learning / "owner-learning.json"
    # Only the original PostgreSQL edition stored task deadlines in REAL.
    exact = POSTGRES_UPGRADES[_previous_version(previous_src)] == "stored_deadline_evidence"
    old, new = _previous_hash(previous_src), source_hash()
    if not owner_path.is_file() or not marker_path.is_file():
        raise ValueError("owner_upgrade_missing_files")
    with (root / "owner.lock").open("a+b") as lock:
        lock_file(lock)
        owner = json.loads(owner_path.read_text(encoding="utf-8-sig"))
        marker = json.loads(marker_path.read_text(encoding="utf-8-sig"))
        if (
            owner.get("schema") != "era-standalone-session-v1"
            or marker.get("schema") != "era-owner-learning-root-v1"
            or owner.get("namespace") != namespace
            or marker.get("namespace") != namespace
            or not namespace
            or marker.get("learning") is not True
            or marker.get("frozen") is not False
            or marker.get("database") != str(learning / "era.db")
            or marker.get("learning_root") != str(learning)
            or any(
                owner.get(k) != str(root / v)
                for k, v in (("data_root", ""), ("learning_root", "learning"), ("runtime_root", "runtime"), ("journal_root", "journals"))
            )
        ):
            raise ValueError("owner_upgrade_binding_mismatch")
        state = root / "owner-upgrade.json"
        proof = {"namespace": namespace, "from": old, "to": new, "requests_sha256": digest(deadlines)}
        prior = json.loads(state.read_text(encoding="utf8")) if state.exists() else None
        pins = (owner.get("source_sha256"), marker.get("source_sha256"))
        chained = exact and pins == (old, old) and _completed_step(prior, namespace, old)
        if prior is not None and prior != proof and not chained:
            raise ValueError("owner_upgrade_plan_changed")
        if prior == proof and pins == (new, new):
            return {"status": "already_applied"}
        if pins != (old, old) and not (prior == proof and pins == (old, new)):
            raise ValueError("owner_upgrade_source_mismatch")
        result = check_or_upgrade(root, namespace, deadlines, exact=exact)
        if apply:
            if chained:
                archive = root / "owner-upgrade-history" / (digest(prior) + ".json")
                if archive.exists() and json.loads(archive.read_text(encoding="utf8")) != prior:
                    raise ValueError("owner_upgrade_history_conflict")
                if not archive.exists():
                    archive.parent.mkdir(exist_ok=True)
                    write_json(archive, prior)
            write_json(state, proof)
            result = check_or_upgrade(root, namespace, deadlines, apply=True, exact=exact)
            write_json(marker_path, {**marker, "source_sha256": new})
            write_json(owner_path, {**owner, "source_sha256": new})
        return {"status": "applied" if apply else "checked", **result}


def main() -> None:
    """Run a preflight by default. Applying requires an explicit command-line switch."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", action="store_true", help="show supported PostgreSQL upgrades and exit")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--namespace")
    parser.add_argument("--previous-src", type=Path)
    parser.add_argument("--deadlines", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.matrix:
        if any(value is not None for value in (args.root, args.namespace, args.previous_src, args.deadlines)) or args.apply:
            parser.error("--matrix is a standalone command")
        print(json.dumps(upgrade_matrix()))
        return
    if not args.root or not args.namespace or not args.previous_src:
        parser.error("--root, --namespace and --previous-src are required for an upgrade")
    deadlines = json.loads(args.deadlines.read_text(encoding="utf-8-sig")) if args.deadlines else []
    if not isinstance(deadlines, list):
        raise ValueError("expected_original_request_list")
    print(json.dumps(upgrade(args.root, args.namespace, args.previous_src, deadlines, apply=args.apply)))


if __name__ == "__main__":
    main()
