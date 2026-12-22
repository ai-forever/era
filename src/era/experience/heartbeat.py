"""Run one maintenance cycle over active memory.

The lock and minimum interval limit overlapping cycles. Model work needs
an active role scope and remains bounded by its deadlines and call limits."""

from __future__ import annotations

from ..storage.heartbeat_records import HeartbeatRecords

import json
import logging
import os
import threading
import time
from pathlib import Path

from ..foundation import config, domain_settings
from ..storage import database as db


def state_path() -> Path:
    """Return the maintenance ticker state file of the active installation."""
    return config.DATA_DIR / "heartbeat.json"


def lock_path() -> Path:
    """Return the lock file that admits one maintenance ticker per installation."""
    return config.DATA_DIR / "heartbeat.lock"


LOCK_STALE_S = 2 * 3600


def _state() -> dict:
    try:
        return json.loads(state_path().read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(s: dict) -> None:
    config.ensure_dirs()
    state_path().write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")


def _acquire_lock() -> bool:
    path = lock_path()
    config.ensure_dirs()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, str(time.time()).encode())
        except BaseException:
            os.close(fd)
            path.unlink(missing_ok=True)
            raise
        os.close(fd)
        return True
    except FileExistsError:
        try:  # Reclaim an expired lock.
            if time.time() - float(path.read_text().strip() or path.stat().st_mtime) > LOCK_STALE_S:
                path.unlink()
                return _acquire_lock()
        except (OSError, ValueError):
            pass
        return False


def _release_lock() -> None:
    try:
        lock_path().unlink()
    except OSError:
        pass


def pending_summary() -> dict:
    """List work awaiting an owner's decision without performing maintenance."""

    store = db.heartbeat_records()
    return {
        "гейты_ожидают": [dict(r) for r in store.pending_gates(db.now())],
        "mindset_предложения": [dict(r) for r in store.pending_mindset()],
        "агенты_на_пересборку": [r["id"] for r in store.flagged_agents()],
        "открытые_заимствования": store.open_borrow_count()[0],
    }


def _rebuild_candidates(store: HeartbeatRecords) -> list[str]:
    """Find agents marked for rebuild or with enough completed tasks since their generation began."""
    from . import settings

    out = [r["id"] for r in store.flagged_agents()]
    n_after = settings.get_int("REBUILD_AFTER_CLOSED")
    out.extend(store.agents_ready_after_closures(n_after))
    return out


def _harness_candidates(store: HeartbeatRecords) -> list[str]:
    """Find environments with repeated discrepancies since their last harness evolution."""
    from . import envs, settings

    n_after = settings.get_int("HARNESS_EVOLVE_AFTER_FAILS")
    out = []
    for e in envs.list_active():
        h = envs.harness_active(e["name"])
        since = h["created_at"] if h else 0
        n = store.harness_failures(e["name"], since)[0]
        if n >= n_after:
            out.append(e["name"])
    return out


@domain_settings.bind()
def tick(force: bool = False, status_only: bool = False) -> dict:
    """Run one maintenance cycle and return its report, including items pending owner review."""
    from . import borrows, envs, fa, gates, metrics, mindset, settings, weights
    from . import operations

    if operations.held_out():
        return {"skipped": "frozen_profile", "mode": "status" if status_only else "tick"}
    if status_only:
        return {"mode": "status", "pending": pending_summary()}

    if not _acquire_lock():
        return {"skipped": "Another maintenance tick holds the lock."}

    try:
        st = _state()
        min_gap = settings.get("HEARTBEAT_MIN_INTERVAL_MIN") * 60
        if not force and time.time() - st.get("last_at", 0) < min_gap:
            return {"skipped": "интервал", "last_at": st.get("last_at"), "pending": pending_summary()}
        t0 = time.time()
        max_gens = settings.get_int("HEARTBEAT_MAX_GENERATIONS")
        report: dict = {"actions": []}
        from .mutation_ops import model_work_blocked

        store = db.heartbeat_records()
        # Expire leases and tidy the journal without model calls.
        n_b = borrows.expire_stale()
        n_g = gates.expire_stale()
        # Forget terminal sessions older than one day and keep their tasks.
        with db.atomic():
            db.heartbeat_records().expire_sessions(db.now() - 86400)
        weights.recompute_all()
        report["actions"].append(f"Expired borrows: {n_b}, expired approval requests: {n_g}")
        # Report dangling references left by incremental migrations for the owner to inspect.
        viol = db.integrity_check()
        if viol:
            report["actions"].append(f"Integrity violations: {viol}")
            db.log("целостность.нарушения", "", viol)
        else:
            report["actions"].append("Integrity check passed")

        # Snapshot metrics to track changes over time.
        snap = metrics.compute()
        with db.atomic():
            store.save_metrics(db.new_id("mts"), db.now(), json.dumps(snap, ensure_ascii=False))
        report["actions"].append(f"Memory artifacts: {snap['nonretired_artifacts']} not retired, {snap['status_readable_artifacts']} readable by status")

        # Retry pending outcome verification within the maintenance budget.
        from . import verifier

        for r_ in store.pending_verifications():
            if model_work_blocked():
                break
            try:
                v = verifier.verify_task(r_["task_id"])
                if v and v["verified"] is not None:
                    report["actions"].append(f"Outcome verification for {r_['task_id']}: {'verified' if v['verified'] else 'reported'}")
            except Exception as e:  # noqa: BLE001
                report["actions"].append(f"Outcome verification failed: {e}")

        # Condense repeatedly paired verified artifacts into a new skill within the tick budget. The panel reviews it before use; each original remains linked.
        if not model_work_blocked():
            from . import condense

            try:
                made = condense.tick()
                if made:
                    report["actions"].append("Condensed: " + "; ".join(f"{m['artifact_id']} from {len(m['sources'])} sources" for m in made))
            except Exception as e:  # noqa: BLE001
                report["actions"].append(f"Condensation failed: {e}")

        # Evaluate candidate agent generations within the cost and count limits.
        gens_done = 0
        for agent_id in _rebuild_candidates(store):
            if gens_done >= max_gens or model_work_blocked():
                report["actions"].append("Generation evaluation reached the tick limit. Remaining items are pending.")
                break
            try:
                g = fa.next_generation(agent_id)
                gens_done += 1
                report["actions"].append(f"Generation {agent_id}: {'released' if g.get('passed') else 'rejected'} ({g.get('mode')})")
            except Exception as e:  # noqa: BLE001
                report["actions"].append(f"Generation {agent_id} failed: {e}")

        # Consider harness evolution for environments with repeated failures.
        for env_name in _harness_candidates(store):
            if model_work_blocked():
                break
            try:
                ev = envs.evolve_harness(env_name)
                report["actions"].append(f"Harness {env_name}: {'mutation accepted' if ev.get('accepted') else 'mutation rejected'}")
            except Exception as e:  # noqa: BLE001
                report["actions"].append(f"Harness {env_name} failed: {e}")

        # Prepare a mindset proposal for human review.
        n_events = store.event_count()[0]
        has_pending = store.has_mindset()
        if not has_pending and not model_work_blocked() and n_events - st.get("events_at_proposal", 0) >= settings.get_int("MINDSET_PROPOSE_AFTER_EVENTS"):
            try:
                p = mindset.propose()
                st["events_at_proposal"] = n_events
                report["actions"].append(f"Mindset proposal {p['proposal_id']} ({p['part']}) awaits your decision")
            except Exception as e:  # noqa: BLE001
                report["actions"].append(f"Mindset update failed: {e}")

        report["usage"] = metrics.llm_usage(since=t0)
        report["spent_usd"] = report["usage"]["cost_usd"]
        st["last_at"] = time.time()
        st["last_report"] = report["actions"]
        _save_state(st)
        db.log("heartbeat.такт", "", {"actions": report["actions"], "spent": report["spent_usd"]})
    finally:
        _release_lock()

    report["pending"] = pending_summary()
    return report


_ticker_lock = threading.Lock()
_ticker = None
_START_DELAY_S = 120
_INTERVAL_S = 15 * 60


class MaintenanceTicker:
    """Compatibility handle for hosts explicitly requesting periodic maintenance."""

    def __init__(self) -> None:
        from contextvars import Context

        self._stop = threading.Event()
        # A long-lived maintenance thread must never inherit a caller's model
        # role, token budget or remaining authority to mutate experience.
        self._thread = threading.Thread(target=Context().run, args=(self._loop,), daemon=True, name="era-heartbeat")

    def _loop(self) -> None:
        try:
            if self._stop.wait(_START_DELAY_S):
                return
            while not self._stop.is_set():
                try:
                    tick()
                except Exception as exc:
                    logging.getLogger(__name__).warning("maintenance tick failed: %s", type(exc).__name__)
                if self._stop.wait(_INTERVAL_S):
                    return
        finally:
            db.close()

    def stop(self, timeout: float | None = None) -> bool:
        """Wake a waiting ticker and join it; an active cycle finishes its transaction."""
        self._stop.set()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout)
        return not self._thread.is_alive()


def start_ticker() -> MaintenanceTicker | None:
    """Start one ticker for the embedding process. ERA_TICKER=0 disables it."""
    global _ticker
    if not config.ticker_enabled():
        return None
    with _ticker_lock:
        if _ticker is None or not _ticker._thread.is_alive():
            _ticker = MaintenanceTicker()
            _ticker._thread.start()
        return _ticker
