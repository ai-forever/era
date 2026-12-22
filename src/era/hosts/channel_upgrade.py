"""Review or restore channel addresses under the exclusive lock of a local standalone owner."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from ..foundation.runtime_io import digest
from ..experience.channel_upgrade import manage
from .standalone_session import StandaloneSession


def administer(config: Path, action: str, *, decisions: list | None = None, plan: dict | None = None, approval: str | None = None) -> dict:
    """Bind the plan to this profile. Never switch while an owner operation is unresolved."""
    with StandaloneSession(config) as session:
        if action in ("apply", "rollback"):
            if session.service.db.execute("SELECT 1 FROM blocking_stages LIMIT 1").fetchone():
                raise RuntimeError("standalone_address_requires_resolved_operations")
            tasks = session.status()["tasks"] if session.binding else []
            if not isinstance(tasks, list) or any(t["state"] in {"running", "recovery_required"} for t in tasks):
                raise RuntimeError("standalone_address_requires_idle_owner")
        owner = digest([str(session.root), session.config["namespace"]])
        return manage(owner, action, decisions=decisions, plan=plan, approval=approval)


def main() -> None:
    """Write JSON previews to a new owner-selected path or print a compact switch receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inventory", "preview", "apply", "rollback"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--decisions", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--approve")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.action in ("inventory", "preview"):
        if not args.out or args.plan or args.approve or (args.action == "inventory" and args.decisions):
            parser.error("use --out with an optional --decisions file for preview")
    elif args.out or args.decisions or not args.approve or bool(args.plan) != (args.action == "apply"):
        parser.error("use --approve REVISION and --plan FILE for apply only")
    decisions = json.loads(args.decisions.read_text("utf-8-sig")) if args.decisions else None
    review = json.loads(args.plan.read_text("utf-8-sig")) if args.plan else {}
    result = administer(args.config, args.action, decisions=decisions, plan=review.get("plan"), approval=args.approve)
    if args.out:
        with args.out.open("x", encoding="utf-8") as file:
            json.dump(result, file, ensure_ascii=False, indent=2)
        doc = result["plan"]
        result = {"revision": result["revision"], "cards": doc["cards"], "changes": len(doc["changes"]), "pending": len(doc["pending"])}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
