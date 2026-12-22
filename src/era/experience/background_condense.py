"""Submit a single owner-approved condensation request to an independent Era process."""

from __future__ import annotations

import os
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable

from .memory_readiness import strict_json
from ..foundation.runtime_io import external_path


def start(request_path: str | Path, inspect: Callable[[Path], dict[str, object]]) -> dict[str, object]:
    """Submit the exact request once. Use owner status/cancel with its original operation ID.

    An existing or ambiguous receipt always goes back to the caller. The child
    uses the same durable claim, learning checks and model limits as a manual run.
    """
    path = external_path(request_path)
    data = path.read_bytes()
    request = strict_json(data.decode("utf-8-sig"))
    if not isinstance(request, dict) or request.get("stage") != "condense":
        raise ValueError("background_requires_condensation_request")
    # Keep the checked request stable even if an operator edits the source file
    # while the child starts. The stage reads it before recording a durable claim.
    with tempfile.TemporaryDirectory(prefix="era-owner-request-") as directory:
        snapshot = Path(directory) / "request.json"
        snapshot.write_bytes(data)
        previous = inspect(snapshot)
        if previous["state"] != "not_found":
            return {**previous, "submitted": False}
        deadline = request.get("scope", {}).get("deadline_unix")
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= time.time():
            raise ValueError("valid_owner_deadline_required")
        # A caller's working directory and PYTHONPATH must not select a
        # different Era implementation for this approved request. Keep
        # development checkouts and installed wheels on the same origin.
        package_root = str(Path(__file__).resolve().parents[2])
        entry = "import sys; sys.path.insert(0,sys.argv.pop(1)); from era.hosts.owner_stage_cli import main; raise SystemExit(main())"
        child = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", entry, package_root, "run", "--request", str(snapshot)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while True:
                status = inspect(snapshot)
                if status.get("recorded_state") == "running":
                    return {"state": "submitted", "operation_id": status["operation_id"], "submitted": True, "automatic_retry_permitted": False}
                if status["state"] != "not_found" and status.get("reason") != "incomplete_local_record":
                    return {**status, "submitted": True}
                if child.poll() is not None:
                    final = inspect(snapshot)
                    if final["state"] == "not_found":
                        raise RuntimeError("owner_stage_exited_before_claim")
                    return {**final, "submitted": True}
                if time.time() >= deadline:
                    return {
                        "state": "unknown",
                        "operation_id": request["operation_id"],
                        "reason": "owner_claim_unconfirmed_at_deadline",
                        "automatic_retry_permitted": False,
                    }
                time.sleep(0.025)
        finally:
            # An embedding process can continue serving other owners. Reap the
            # child on exit without interrupting an already admitted mutation.
            if child.poll() is None:
                threading.Thread(target=child.wait, daemon=True).start()
