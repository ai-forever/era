---
name: era
description: Set up Era Standalone in Codex and connect the current chat to an owner's memory. Use for model or proxy configuration, requesting experience for a task, or finishing work started with Era.
---

# Era

The owner selects one mode. In Bastion the FA and verifier normally read the task independently. The FA can resolve a disagreement, ask for context or decline. Solo delegates review to the FA alone. Anarchy imports trusted material and searches by relevance. If Era reports `independent_readings_disagree`, do not treat it as empty memory or silently substitute another card. Explain the disputed choice if known and clarify it with the user. Reuse an existing receipt after a lost response. Never replay a model call automatically.

For a new installation or a different provider, use the [setup guide](references/setup.en.md). If the owner supplies an HTTPS client profile, use the [network workflow](references/network.en.md). For an existing local setup, use its installed interpreter, absolute `owner-session.json` path and the current project's working directory. [Русская версия](references/workflow.ru.md)

If a batch is restricted, keep unrelated work separate. Ask the owner for a current status bound to that batch and fresh approval for the specific action. A repeated serial or a past delivery does not grant permission. See docs/en/evidence.md in the release bundle.

## Work in the current chat

When the user asks to use Era, run `status`, then `ask` with the actual task text and a task key unique to this objective. Read the resulting `worker_brief` and `slice.artifacts` before doing the task. The chat identity comes from the current `CODEX_THREAD_ID`. A status response by itself does not demonstrate retrieval. Empty memory can supply no cards.

```powershell
& $eraPython -I -B -m era.hosts.desktop_session --config $eraConfig status
& $eraPython -I -B -m era.hosts.desktop_session --config $eraConfig ask --task-key $taskKey --text $taskText
```

If the slice reports a protocol failure during situation encoding, the current chat can run `retry-encoding --task-key <original-key> --recovery-id <stable-id>` with the same configuration. Reuse that recovery ID after a lost reply. An available empty slice is a normal result.

If `slice.clarification` offers choices, resolve the intent with the user when needed. Pass the original clarification ID and a listed choice ID. A conditional preview identifies a precondition to check. Only a trusted host observation receipt or signed event supports `follow-up`; the worker's own conclusion cannot establish the fact.

```powershell
& $eraPython -I -B -m era.hosts.desktop_session --config $eraConfig clarify --task-key $taskKey --clarification-id $clarificationId --choice-id $choiceId
& $eraPython -I -B -m era.hosts.desktop_session --config $eraConfig follow-up --task-key $taskKey --observation-event-id $eventId --query $taskText
```

Do the requested work and check the result. Without a trusted capture, omit `application_reports` and finish with the task outcome, journal and result. If the host integration supplies an observation, submit it via `follow-up` for the same task. Inspect `slice.application_evidence.captured`. Never manufacture observations or signatures.

For an actually used card with captured support, copy its draft from `slice.application_templates`. Preserve its ID, version, hash and condition IDs. Supply top-level `evidence` with an exact `excerpt` and an available `ref` such as `journal:1`. Record observed conditions separately with their evidence. An unknown condition does not replace proof of use. A `file:<path>` reference requires a host-captured file read. Cite public sources in the result.

Write the actual `outcome` (`success`, `failure` or `unknown`), `journal` and `result` in a UTF-8 JSON report. Use the same chat and task key to finish. If Era returns `report_needs_correction`, correct the named field and resubmit the same report. For cancellation, use `interrupt --task-key <key>`. Check the terminal receipt and present the substantive result to the user.

```powershell
& $eraPython -I -B -m era.hosts.desktop_session --config $eraConfig finish --task-key $taskKey --report-file $reportPath
```

`status.publication_mode=report_only` means finishing records the worker's unverified claim. The managed terminal uses `request_on_report`. Read `publication_receipt.decision`, `reason` and `accepted_versions` before describing a new card. `model_calls` covers the service-model calls captured for this task; provider details that the transport did not report remain null. [Publication routes](references/publication.en.md)

On observation_refresh_incomplete, retry the same signed follow-up in the original chat with the original task key, query and observation file. Do not start a new task or interrupt the current one for this recovery.

On independent_readings_disagree, keep the disputed fact unresolved. Ask for the missing confirmation or a signed current observation. Do not retry the same question to force agreement. New installations can issue two model calls per relevant fact domain, up to four when both are needed.

Local Desktop chats share one owner in turn. If another task is active, report the reason and the returned `next_action`. Finish or interrupt it from its original chat. If that chat has disappeared, the owner can use expiry recovery after its original deadline. Do not select another memory or replay an unresolved publication to bypass ownership.
