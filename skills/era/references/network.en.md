# Use a network memory in a Codex chat

Use the installed Era interpreter and the owner's client JSON profile. It contains `endpoint`, `namespace`, `ca`, `cert` and `key`. Pass the path to TLS and keep private keys and private journals out of chat. [Русская версия](network.md)

1. Use the current `CODEX_THREAD_ID` for `session` and choose a stable `task` for this request. Save the original JSON in the chat's temporary working directory. Send `open` with the task text and an absolute Unix `deadline`. Keep that deadline on retry.
2. Send `query` with the same session and task. Check the use conditions of `artifacts` and assess `advisories` as advice. For `state="clarification_required"` and `phase="read"`, send `answer_clarification` with the latest `clarification_id` and `answer`. Use `unknown` when the worker cannot add information. A read-only client can finish with `close`.
3. After the work, a writer sends `report` with the same session and task, a stable `operation`, `journal`, `result`, the observed `outcome` and only the material intended for sharing. For a Solo follow-up add only `clarification_id` and `clarification_answer` to the original report. In Bastion send the complete revised `positive_experience` and append observations, or keep the structured proposal and answer `unknown` with the current ID. Anarchy skips interviews. Check `admitted` for accepted IDs and versions.
4. For a missing reply, send `{"action":"receipt","operation":"<same-key>"}`. On `operation_not_found` or `unknown_operation`, retry the last saved request unchanged. For `unresolved`, preserve the key and ask the owner to inspect the journal. For `borrow_no_longer_valid`, stop using the former revision.

```json
{"action":"query","session":"chat-a","task":"review-1","query":"What should I check when matching two rows?"}
```

```text
<python> -I -B -m era.hosts.network request --profile <client.json> --request-file <request.json>
```

Report a denied request, unavailable connection or empty result as observed. Use the installation the owner specified. Revocation uses a separate administrative profile. The extracted distribution contains the owner's deployment guide in `docs/en/network.md`.
