# Share an owner's memory over HTTPS

An Era owner serves one installation and namespace. Clients need the package, an HTTPS endpoint, a trust anchor and their own certificate and private key. The owner keeps the database, model connection and journal. [Русская версия](../ru/network.md)

## Configure the owner

1. Create a learning-enabled installation using the [setup guide](../../skills/era/references/setup.en.md). Finish any active local session before starting the service with that installation's `owner-session.json`.
2. Issue a TLS server certificate with its DNS name or IP address in the subject alternative name. Give every client a separate TLS client certificate. Each side's `--ca` identifies the authority it trusts for the **peer**.
3. Compute each client's SHA-256 fingerprint over the DER certificate. For the output of `openssl x509 -in client.crt -noout -fingerprint -sha256`, remove the colons and lowercase the hexadecimal characters. Use those 64 characters as keys in the owner's `grants.json`. Replace the placeholders below.

```json
{"clients":{
  "<fingerprint A>":{"client":"terminal-a","agent":"analyst","namespace":"team","permissions":["read","publish"]},
  "<fingerprint B>":{"client":"terminal-b","agent":"analyst","namespace":"team","permissions":["read"]}
}}
```

Restrict write access to this file to the service administrator. The service defaults to loopback. For a remote deployment use a specific reachable interface and the site's network access rules.

```text
python -m era.hosts.network serve --config /data/era/owner-session.json --grants /data/era/grants.json --ca clients-ca.crt --cert server.crt --key server.key --host 192.0.2.10 --port 8443
```

Different clients can keep tasks open concurrently. The owner serializes work on tasks, so a long model call can delay another request. A committed Bastion receipt can be read separately.

## Open, query and report

Store the following profile on the client. Relative paths resolve from its directory. TLS 1.2 or newer verifies the server's certificate chain and name.

```json
{"endpoint":"https://era.example.org:8443","namespace":"team","ca":"server-ca.crt","cert":"client.crt","key":"client.key"}
```

Write one UTF-8 JSON request per file and run `python -m era.hosts.network request --profile client.json --request-file request.json`. The client supplies the profile namespace. Without a profile, pass `--endpoint`, `--ca`, `--cert` and `--key`, supply `namespace` explicitly in the JSON, and read it from stdin or a request file. The same operations work through Python.

The following example uses a disposable, collection-enabled owner and a client with `read` and `publish`. It can call models and publish a sample procedure. Use fresh session and operation identifiers for each new run. Save the original requests, absolute deadline and owner mode before dispatch for recovery. The sample has no further observations, so it answers an FA question once with `unknown`.

```python
import time
from era.hosts.network import NetworkClient

client = NetworkClient("client.json")
scope = {"session": "chat-a", "task": "order-review"}
opening = {**scope, "action": "open", "deadline": time.time() + 900,
           "text": "Count distinct orders in a sample where IDs restart daily."}
opened = client.request(opening)
context = opened["experience_request"]["context_id"]
reply = client.request({**scope, "action": "query"})
if reply.get("state") == "clarification_required" and reply.get("phase") == "read":
    reply = client.request({**scope, "action": "answer_clarification",
                            "clarification_id": reply["clarification_id"], "answer": "unknown"})
recovery = reply.get("encoding_recovery")
if (reply.get("state") in {"clarification_required", "declined", "cancelled"}
        or reply.get("clarification") or (recovery and recovery.get("status") != "recovered")
        or (reply.get("availability") or {}).get("status") == "unavailable"):
    raise RuntimeError("Inspect the read response before continuing", reply)

rows = [("A17", "2026-03-04"), ("A17", "2026-03-05"), ("A17", "2026-03-04")]
count = len(set(rows))
if count != 2:
    raise ValueError("Unexpected count")
journal = f"Three rows with ID A17 on two dates yielded {count} distinct orders."
item = {"type": "procedure", "status": "observed_success",
        "goal": "Count distinct orders.", "when": "Order IDs restart daily.",
        "action": "Count distinct pairs of order ID and order date.",
        "result": journal, "check": "Compare the count with the two expected orders.",
        "limits": "Each ID must be unique within its day.", "evidence": journal}
report = {**scope, "action": "report", "operation": "order-review-result",
          "outcome": "success", "journal": journal, "result": journal,
          "positive_experience": {"context_id": context, "items": [item]}}
receipt = client.request(report)
if receipt.get("state") == "clarification_required":
    report = {**report, "clarification_id": receipt["clarification_id"],
              "clarification_answer": "unknown"}
    receipt = client.request(report)
print(receipt["state"], receipt.get("admitted", []))
```

A completed receipt lists admitted versions in `admitted`. In Bastion an `unknown` or `interrupted` report outcome puts publication on hold. An `unknown` **answer** asks the FA to decide on existing evidence. A second client opens a separate task and compares the admitted ID and version with the entries in `artifacts` for Bastion or `advisories` for Solo and Anarchy. The grant establishes the client and agent identity.

## Continue an interview

Keep the session, task and report operation fixed. When `state="clarification_required"`, use the latest `clarification_id`. An empty list during an interview is provisional. Wait for a decision before comparing versions or reporting on the task. An explicit `decline` ends a reader or Solo interview. Task interpretation and contributor interviews allow two question rounds each. A separate Bastion fact lookup can ask one question in `clarification`.

| Pending request | Response |
| --- | --- |
| Bastion or Solo task interpretation (`phase="read"`) | Send `answer_clarification` with `answer` and the current ID. See [prepare_read_answer](../../examples/recall.py). |
| Solo contribution (`phase="write"`) | Add only `clarification_id` and `clarification_answer` to the original `report`. See [prepare_answer](../../examples/contributor.py). |
| Bastion contribution | Send the complete revised `positive_experience` with the current ID at report level. Append fresh observations to the journal. If none are available, keep the structured proposal unchanged and set `clarification_answer="unknown"`. An empty `items` list withdraws all proposals. |

If a Bastion draft started as `experience_candidates`, convert it to the same structured draft before replying `unknown`. Remove `experience_candidates` and use `positive_experience={"context_id": pending["context_id"], "items": [{"action": text} for text in original_texts]}` with the original texts in order. Keep the outcome, journal and result unchanged. Anarchy skips interviews.

## Network permissions

| Mode | Grant | Operations |
| --- | --- | --- |
| All | `read` | `open`, `query`, `close` |
| All | `publish` | `report`, `receipt` |
| All | `revoke` | `revoke` |
| Bastion and Solo | `read` | `answer_clarification` for the reader |
| Bastion | `read` | `retry_encoding` for a recoverable encoding failure |
| Bastion | `publish` | `observation` with a signed host event |
| Bastion | `read` and `guidance` | `query` with `guidance=True`, answers to FA questions bound to that guided request and `clarify_address` with the returned choice identifiers |

Keep the same certificate for a guided exchange. For an encoding recovery send `{**scope, "action": "retry_encoding", "recovery_id": "attempt-1"}`. Replay the same recovery ID on that task for its result. Model administration stays with the owner. [Codex network workflow](../../skills/era/references/network.en.md)

## Recover and revoke

If a report reply is lost, send `{"action":"receipt","operation":"order-review-result"}` with the original publisher profile. Look up the receipt in the original mode, namespace and client/agent identity. A shared graph has separate operation records by mode. A missing receipt after switching modes cannot establish whether the original report was committed.

| Mode | Missing receipt | Conflicting request |
| --- | --- | --- |
| Bastion | `operation_not_found` | After reservation a competing operation or changed normalized payload can return `operation_conflict`. |
| Solo and Anarchy | `unknown_operation` | Changing the original payload for the same operation can return `operation_payload_changed`. |

For a missing receipt in the original scope, resend the last saved request unchanged while the task is valid. In Bastion, `unresolved` calls for the owner to inspect the journal. A pending question may precede the final receipt. Use the same operation for its answer.

For a withdrawal, use a separate administrative grant with the `revoke` permission. Send `{"action":"revoke","artifact":"<id>","reason":"Procedure withdrawn by the owner"}`. In Bastion, replaying an invalidated borrow can return `borrow_no_longer_valid`. In Solo and Anarchy, check the current advisories again. The original receipt retains the historical admission. Atomically removing a certificate grant denies its next requests. To rotate a certificate while keeping access to the same receipts, retain the original namespace, `client` and `agent` in the new grant and include `publish`.

## Check a deployment across two hosts

On the first host, run the owner and client A. On the second host, run client B with its own certificate and directory. Use the network without a shared database or synchronized project files. A submits an admissible item, saves its operation ID and exits. B opens a task, requests the experience and compares the returned ID and version with A's receipt. Retry the original report, revoke its revision, and check both a replay and a fresh query. Check denial for another namespace and an unregistered certificate. Record package versions and the ID/version, responses and owner card counts. A loopback run exercises the protocol on one machine. Independent routing and firewall configuration require two hosts.
