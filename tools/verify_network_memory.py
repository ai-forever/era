"""Use the installed Era SDK and two independently provisioned test profiles.

On A: publish --profile A.json --run <fresh-label>
On A after restarting the owner: recover --profile A.json --run <same-label>
On B: read --profile B.json --run <same-label> --id <card-id> --version <n>
On A: withdraw --profile A.json --run <same-label>
On B: verify-withdrawal --profile B.json --run <same-label> --id <card-id> --version <n>
On B: verify-scope --profile restricted.json --run <same-label>

The owner supplies admission and any model calls. Use an isolated test owner.
Only the run label, admitted ID and version travel between operators.
"""

import argparse
import json
import re
import time
import uuid

from era.hosts.network import NetworkClient
from era.hosts.network_owner import RequestError


PROCEDURE = "Inspect each candidate and select one satisfying all requested constraints."


def published(receipt):
    refs = receipt.get("admitted", [])
    if not receipt.get("report_accepted") or len(refs) != 1:
        raise RuntimeError("The owner did not admit exactly one version; inspect the publication receipt.")
    return refs[0]


def run_check(args):
    client = NetworkClient(args.profile)
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,60}", args.run):
        raise ValueError("Use a fresh run label of 1 to 60 letters, digits, dots, underscores or hyphens.")
    op = "network-qa-" + args.run
    if args.phase == "verify-scope":
        # This profile is provisioned for the acceptance test with a valid
        # certificate and a namespace outside that certificate's grants.
        try:
            client.request({"action": "receipt", "operation": op})
        except RequestError as error:
            if error.status == 403 and str(error) == "access_denied":
                return {"run": args.run, "access_denied": True, "status": error.status}
            raise
        raise RuntimeError("The restricted acceptance profile unexpectedly received a receipt.")
    writer_task = {"session": op, "task": "select"}
    report = {
        **writer_task,
        "action": "report",
        "operation": op,
        "outcome": "success",
        "journal": "Checked the candidates against the requested constraints.",
        "result": "Selected a candidate.",
        "experience_candidates": [PROCEDURE],
    }
    if args.phase == "publish":
        client.request({**writer_task, "action": "open", "text": "Select a candidate.", "deadline": time.time() + 900, "class_hint": "test.select"})
        client.request({**writer_task, "action": "query"})
        return {"run": args.run, **published(client.request(report))}
    if args.phase in {"recover", "withdraw"}:
        original = client.request({"action": "receipt", "operation": op})
        ref = published(original)
        if args.phase == "recover":
            if client.request(report) != original:
                raise RuntimeError("The repeated publication produced a different receipt.")
            return {"same_receipt": True, **ref}
        result = client.request({"action": "revoke", "artifact": ref["id"], "reason": "End of this isolated network acceptance run."})
        if result.get("revoked") != ref["id"]:
            raise RuntimeError("The owner did not confirm the requested withdrawal.")
        return {"withdrawn": ref["id"], "version": ref["version"]}
    if not args.id or args.version is None or args.version < 1:
        raise ValueError("Both --id and a positive --version from the writer are required.")
    reader_task = {"session": "reader-" + uuid.uuid4().hex, "task": "select-again"}
    client.request({**reader_task, "action": "open", "text": "Select a candidate.", "deadline": time.time() + 900, "class_hint": "test.select"})
    items = client.request({**reader_task, "action": "query"})["artifacts"]
    matching = [item for item in items if item["id"] == args.id and item["version"] == args.version]
    if args.phase == "read":
        if len(matching) != 1 or matching[0].get("body") != PROCEDURE:
            raise RuntimeError("The reader did not receive the admitted version and original body.")
    elif matching:
        raise RuntimeError("The reader received the withdrawn version.")
    return {"phase": args.phase, "id": args.id, "version": args.version, "matched": len(matching)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("phase", choices=("publish", "recover", "read", "withdraw", "verify-withdrawal", "verify-scope"))
    parser.add_argument("--profile", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--id")
    parser.add_argument("--version", type=int)
    print(json.dumps(run_check(parser.parse_args()), ensure_ascii=True))
