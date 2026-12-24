"""Run with the Era interpreter and a learning-enabled demo owner's config.

The frame marks are synthetic. This example can call models and publish to the
configured namespace. Use a disposable demo installation. The fixture has no
extra observations, so it answers an FA question once with "unknown".
"""

import json
import sys
import time
import uuid
from pathlib import Path

from era.hosts.standalone_session import StandaloneSession


def versions(records):
    return {(row["id"], row["version"]) for row in records}


def handoff(config):
    admitted = set()
    for level, marks in [("L04", [7, 7, 9]), ("L05", [3, 5, 3, 6])]:
        writer = level == "L04"
        key = f"frames-{level}"
        task = (
            f"Count distinct frames on level {level} from photo marks {marks}. "
            "Each frame has one stable mark, unique within its level. "
            "A frame can appear in more than one photo."
        )
        with StandaloneSession(config) as owner:
            owner.start(uuid.uuid4().hex, "tower", str(Path.cwd().resolve()), client="sdk")
            primary_error = None
            try:
                opened = owner.open_task(
                    key,
                    task,
                    deadline=time.time() + 900,
                    class_hint="frame-count",
                    collect_experience=writer,
                )
                reply = owner.query(key)
                if reply.get("state") == "clarification_required" and reply.get("phase") == "read":
                    reply = owner.answer_clarification(key, clarification_id=reply["clarification_id"], answer="unknown")
                if reply.get("state") in {"clarification_required", "declined", "cancelled"}:
                    print(f"{level} retrieval stopped ({reply['state']}).")
                    return
                recovery = reply.get("encoding_recovery")
                if (
                    reply.get("clarification")
                    or (recovery and recovery.get("status") != "recovered")
                    or (reply.get("availability") or {}).get("status") == "unavailable"
                ):
                    print(f"{level} retrieval needs clarification or recovery. Stopping.")
                    return
                if not writer:
                    cards = reply["advisories"] if reply.get("memory_mode") in {"solo", "anarchy"} else reply["artifacts"]
                    delivered = versions(cards)
                    print("L04 revisions delivered on L05:", sorted(admitted & delivered))

                # Count from the input itself. Delivery alone does not establish use.
                unique = sorted(set(marks))
                counts = {mark: marks.count(mark) for mark in unique}
                if sum(counts.values()) != len(marks):
                    raise ValueError("The frequency table does not cover every photo")
                result = f"{level} has {len(unique)} distinct frames."
                print(result)
                journal = (
                    f"On {level}, I grouped photo marks {marks} by stable frame mark. "
                    f"The distinct marks were {unique}. {result} "
                    f"The frequencies {counts} account for all {len(marks)} photos."
                )
                proposal = None
                if writer:
                    item = {
                        "type": "procedure",
                        "status": "observed_success",
                        "goal": "Count distinct frames from photographs of one level.",
                        "when": "Each frame has a stable mark unique within that level.",
                        "action": "Group the photos by mark and count the distinct marks.",
                        "result": result,
                        "check": "Check that the group sizes sum to the number of photos.",
                        "limits": "Keep levels separate. The same mark can recur on another level.",
                        "evidence": journal,
                    }
                    proposal = {
                        "context_id": opened["experience_request"]["context_id"],
                        "items": [item],
                    }
                draft = {"outcome": "success", "result": result, "journal": journal, "publish": writer, "positive_experience": proposal}
                report = owner.submit_report(key, **draft)
                if writer and report.get("state") == "clarification_required" and report.get("clarification_id"):
                    report = owner.submit_report(key, **draft, clarification_id=report["clarification_id"], clarification_answer="unknown")
                if report.get("state") in {"clarification_required", "declined", "cancelled"}:
                    print("No publication confirmed.")
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                    return
                if writer:
                    receipt = report["publication_receipt"]
                    admitted = versions(receipt["accepted_versions"])
                    print("L04 publication:", receipt["decision"], sorted(admitted))
            except BaseException as error:
                primary_error = error
                raise
            finally:
                try:
                    owner.close()
                except BaseException as cleanup:
                    if primary_error is None:
                        raise
                    primary_error.era_cleanup_error = cleanup
                    primary_error.add_note(f"Closing the {level} session also raised {type(cleanup).__name__}.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python tower.py /path/to/owner-session.json")
    handoff(sys.argv[1])
