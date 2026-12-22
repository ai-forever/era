# Use a network memory in a Codex chat

Use the installed Era interpreter and the owner's client JSON profile. It contains `endpoint`, `namespace`, `ca`, `cert` and `key`. Pass the path to TLS and keep private keys and private journals out of chat. [Русская версия](network.md)

1. Use the current `CODEX_THREAD_ID` for `session` and choose a stable `task` for this request. Save the original JSON in the chat's temporary working directory. Send `open` with the task text and an absolute Unix `deadline`. Keep that deadline on retry.
2. Send `query` with the same session and task. Use only its `artifacts` and check their use conditions. An empty set is a valid response.
3. After completing the work, a writer sends `report` with the same session and task, a stable `operation`, text fields `journal` and `result`, the observed `outcome` (`success`, `failure`, `unknown` or `interrupted`) and zero to five strings in `experience_candidates`. Include only material intended for that memory. Inspect `completed` or `held` and use the accepted `id/version` pairs in `admitted`. With read-only access, return your work directly to the user.
4. For a missing reply, send `{"action":"receipt","operation":"<same-key>"}`. If it returns `operation_not_found`, retry the original report unchanged. For `unresolved`, preserve the key and ask the owner to inspect the journal. For `borrow_no_longer_valid`, stop using the former revision.

```json
{"action":"query","session":"chat-a","task":"review-1","query":"What should I check when matching two rows?"}
```

```text
<python> -I -B -m era.hosts.network request --profile <client.json> --request-file <request.json>
```

Report a denied request, unavailable connection or empty result as observed. Use the installation the owner specified. Revocation uses a separate administrative profile. The extracted distribution contains the owner's deployment guide in `docs/en/network.md`.
