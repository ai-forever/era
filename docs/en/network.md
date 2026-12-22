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

Different clients can keep tasks open concurrently. The owner executes requests sequentially, so a long model call delays subsequent requests.

## Open, query and report

Store the following profile on the client. Relative paths resolve from its directory. TLS 1.2 or newer verifies the server's certificate chain and name.

```json
{"endpoint":"https://era.example.org:8443","namespace":"team","ca":"server-ca.crt","cert":"client.crt","key":"client.key"}
```

Write one UTF-8 JSON request per file and run `python -m era.hosts.network request --profile client.json --request-file request.json`. The client supplies the profile namespace. Without a profile, pass `--endpoint`, `--ca`, `--cert` and `--key`, supply `namespace` explicitly in the JSON, and read it from stdin or a request file. The same operations work through Python.

```python
import time
from era.hosts.network import NetworkClient

client = NetworkClient("client.json")
scope = {"session": "chat-a", "task": "order-review"}
opened = {**scope, "action": "open", "text": "Compare order IDs and dates.",
          "deadline": time.time() + 900}
client.request(opened)
result = client.request({**scope, "action": "query", "query": "How do I handle a repeated ID?"})
# After completing the actual work, report the observed outcome.
report = {**scope, "action": "report", "operation": "order-review-result",
          "outcome": "success", "journal": "Checked the dates against the order IDs.",
          "result": "Verified duplicate rows.",
          "experience_candidates": ["Check the date before merging rows with the same order ID."]}
receipt = client.request(report)
```

Save the original request bodies and absolute deadline for retries. `query` returns the artifacts the owner authorized for this task. A report asks the owner to assess the proposed experience. Only `admitted` identifies an accepted ID and version. An `unknown` or `interrupted` outcome is held. A second client needs its own session and task before querying. It can receive an admitted revision when it matches the query and its use conditions. The service takes client and agent identity from the grant. Task names can coincide across clients.

## Recover and revoke

If a report reply is lost, use `{"action":"receipt","operation":"order-review-result"}` with the same client profile. An identical report returns its saved receipt. Different contents under its operation ID get `operation_conflict`. For `operation_not_found`, resend the original report unchanged. For `unresolved`, give the owner the operation ID to inspect the journal.

For a withdrawal, use a separate administrative grant with the `revoke` permission. Send `{"action":"revoke","artifact":"<id>","reason":"Procedure withdrawn by the owner"}`. A replay of an invalidated borrow receives `borrow_no_longer_valid`. The original publication receipt records the revision that was admitted at the time. Atomically removing a certificate grant denies its next requests. To rotate a certificate while keeping access to the same receipts, retain the original `client` and `agent` in its new grant.

## Check a deployment across two hosts

On the first host, run the owner and client A. On the second host, run client B with its own certificate and directory. Use the network without a shared database or synchronized project files. A submits an admissible item, saves its operation ID and exits. B opens a task, requests the experience and compares the returned ID and version with A's receipt. Retry the original report, revoke its revision, and check both the old borrow and a fresh query. Check denial for another namespace and an unregistered certificate. Record package versions and the ID/version, responses and owner card counts. A loopback run exercises the protocol on one machine. Independent routing and firewall configuration require two hosts.

For a protocol failure during situation encoding, a client with read permission can send `{**scope, "action": "retry_encoding", "recovery_id": "attempt-1"}`. Keep the same session, task and recovery ID to retrieve its result.

The network client supports open, query, retry_encoding, report, receipt and administrative revocation. Signed host events, additional long-document reads and model administration have separate local interfaces. [Codex network workflow](../../skills/era/references/network.en.md)
