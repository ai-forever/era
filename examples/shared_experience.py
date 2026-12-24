"""Transfer a pagination fix between two SDK sessions using a disposable Era owner.

Era can call paid models and publish to the configured namespace. Both API
endpoints are local fixtures. No requests are made to a project API. The demo
answers an FA question once with "unknown" when it has no more observations.
"""

import argparse
from pathlib import Path
import re
import time
import uuid

from era.hosts.standalone_session import StandaloneSession


# The server caps pages at three rows but can filter rows after pagination.
ISSUES = {None: ([11, 12], {"X-Page-After": "a"}), "a": ([13], {})}
REVIEWS = {None: ([21], {"X-Page-After": "b"}), "b": ([], {"X-Page-After": "c"}), "c": ([22, 23], {})}


def import_ids(pages, header):
    """Follow opaque cursors within the fixture, including across empty pages."""
    ids, visited = [], set()
    cursor = None
    while True:
        if cursor in visited:
            raise ValueError("Repeated pagination cursor")
        visited.add(cursor)
        rows, headers = pages[cursor]
        ids.extend(rows)
        cursor = headers.get(header)
        if not cursor:
            return ids


def revision(card):
    return card["id"], card["version"]


def publish(owner, key, opened):
    before = ISSUES[None][0]
    after = import_ids(ISSUES, "X-Page-After")
    if after != [11, 12, 13]:
        raise ValueError("Issue import did not match the fixture")
    print(f"1. /issues   Short-page cutoff: {before}. Fixed import: {after}.")
    journal = "The first page had two of three rows but supplied cursor a. Following it recovered issue 13 exactly once."
    item = {
        "type": "procedure",
        "status": "observed_success",
        "goal": "Import every record from the Forge API.",
        "when": "A Forge list endpoint returns filtered pages with opaque continuation cursors.",
        "action": "Follow the X-Page-After response header until absent, even on short or empty pages. Reject repeated cursors.",
        "result": "Imported issue IDs 11, 12 and 13 in order.",
        "check": "Compare the complete ordered ID list with the fixture.",
        "limits": "Only use this rule for Forge endpoints with the same pagination contract.",
        "evidence": journal,
    }
    draft = {
        "outcome": "success",
        "journal": journal,
        "result": item["result"],
        "positive_experience": {"context_id": opened["experience_request"]["context_id"], "items": [item]},
        "publish": True,
    }
    report = owner.submit_report(key, **draft)
    if report.get("state") == "clarification_required" and report.get("clarification_id"):
        report = owner.submit_report(key, **draft, clarification_id=report["clarification_id"], clarification_answer="unknown")
    if report.get("state") in {"clarification_required", "declined", "cancelled"}:
        print("No publication confirmed.", report["state"])
        return set()
    receipt = report["publication_receipt"]
    accepted = {revision(ref) for ref in receipt["accepted_versions"]}
    print("Publication:", receipt["decision"], "Accepted revisions:", sorted(accepted))
    return accepted


def reuse(cards, accepted):
    """Only read a header name from a matching revision. Never execute card text."""
    matches = [card for card in cards if revision(card) in accepted]
    if not matches:
        print("2. /reviews  No accepted revision from session 1 was delivered.")
        return False
    for card in matches:
        print("2. /reviews  Received revision:", revision(card))
        names = set(re.findall(r"(?i)\bX-[a-z0-9-]+\b", card["body"]))
        available = {name.lower(): name for name in REVIEWS[None][1]}
        headers = {available[name.lower()] for name in names if name.lower() in available}
        if len(headers) == 1:
            header = headers.pop()
            ids = import_ids(REVIEWS, header)
            print(f"Header from card: {header}. Short-page cutoff: {REVIEWS[None][0]}. Imported: {ids}.")
            if ids != [21, 22, 23]:
                raise ValueError("Review import did not match the fixture")
            return True
    print("Revision delivered, but the demo could not identify the cursor header in its body.")
    return False


def demo(config):
    accepted = set()
    for key in ("issues", "reviews"):
        writer = key == "issues"
        with StandaloneSession(config) as owner:
            owner.start(uuid.uuid4().hex, "forge", str(Path.cwd().resolve()), client="sdk")
            try:
                opened = owner.open_task(
                    key,
                    f"Fix the Forge API client to import every record from /{key}. Filtered pages can be shorter than the page limit.",
                    deadline=time.time() + 900,
                    class_hint="forge-pagination",
                    collect_experience=writer,
                )
                reply = owner.query(key)
                if reply.get("state") == "clarification_required" and reply.get("phase") == "read":
                    reply = owner.answer_clarification(key, clarification_id=reply["clarification_id"], answer="unknown")
                if reply.get("state") in {"clarification_required", "declined", "cancelled"}:
                    print(f"/{key}: retrieval stopped ({reply['state']}).")
                    return False
                recovery = reply.get("encoding_recovery")
                if (
                    reply.get("clarification")
                    or (recovery and recovery.get("status") != "recovered")
                    or (reply.get("availability") or {}).get("status") == "unavailable"
                ):
                    print(f"/{key}: retrieval needs clarification or recovery. Stopping.")
                    return False
                if writer:
                    accepted = publish(owner, key, opened)
                    if not accepted:
                        return False
                else:
                    cards = reply["advisories"] if reply.get("memory_mode") in {"solo", "anarchy"} else reply["artifacts"]
                    if not reuse(cards, accepted):
                        return False
                    owner.submit_report(
                        key,
                        outcome="success",
                        journal="Used the delivered cursor header in the local client and traversed an empty intermediate page.",
                        result="Verified review IDs 21, 22 and 23 in order.",
                        publish=False,
                    )
                    print("Verified: the same revision supplied the header for a second endpoint.")
                    return True
            finally:
                owner.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Path to a disposable owner-session.json")
    raise SystemExit(0 if demo(parser.parse_args().config) else 1)
