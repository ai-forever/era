# Operate an Era Standalone owner

## Recover a choice

Reconnect to the original owner and session. Repeat `clarify_address` with the original task key, clarification ID and choice ID, or repeat `query` with the original arguments if the choice was committed. A lost response before commit requires the original choice. A confirmed model result is reused, including its original observation time. An unfinished read without a result blocks delivery. Inspect `status()["unresolved_operations"]` and reconcile with the owner records. If the result cannot be established, use `interrupt_task` to close the task with unknown outcome. Do not retry under a new ID to bypass this check.

The root action and up to eight subquestions can request additional checks. Once a field has been checked, a later route cannot refresh its lifetime or reverse a missing observation. Use distinct typed field names for distinct subjects. An output choice never supplies an input fact. A partial response with `ready_to_execute=false` is insufficient to execute the full request. Use `model_call_summary` to inspect completed model calls across stages.

The internal panel record includes a `diagnostic` object per vote. A missing or unrecognised reason code becomes `unclassified`. Keep full journal entries and free-text explanations private. In [Bastion](../../README.md#era-modes), new independent material can enter directly. A related change needs at least two of the three judges’ votes to pass the panel. Solo and Anarchy skip panel review.

Each installation has its own writable memory, model settings and operation journal. Give each independent installation a separate root outside the extracted distribution. Python 3.12 and the packages supplied for your OS are sufficient for offline installation. See the [installation guide](getting-started.md) for installing the wheel and the Codex skill.

## Choose models

Run these examples with the Python from the installed environment. Supply an absolute new data directory and model identifiers available to your account. The context and output limits must fit the selected models.

```text
python -m era.hosts.terminal_cli setup --data-root <directory> --namespace team --model-backend openrouter --fa-model <service-model> --worker-model <worker-model> --context-tokens 16384 --max-output-tokens 2048 --api-key-env OPENROUTER_API_KEY --proxy-env ERA_HTTP_PROXY
python -m era.hosts.terminal_cli setup --data-root <directory> --namespace team --model-backend codex --fa-model <service-model> --worker-model <worker-model> --context-tokens 16384 --max-output-tokens 2048 --codex-use-existing-login
```

Era checks each model request against `--context-tokens` before sending it. The check is deliberately conservative: it counts one token per request byte plus the output allowance, and it never truncates. Admission and review requests carry the candidate, the journal and neighbouring cards, so a small value such as 32768 can make a publication fail with `Owner model input exceeds declared capacity`. The installer default of 262144 avoids that when the models accept such a window.

For OpenRouter, set the API key and, if used, the proxy URL in the named variables in the owner's environment. Omit the proxy option for a direct connection. For Codex, the owner can explicitly enable `--codex-reuse-process`. It reuses the app-server process within the eligible owner scope. Each model call opens a separate ephemeral conversation. Ambiguous model submissions are recorded for recovery. The default model-request timeout is 600 seconds. The task deadline can end the wait sooner.

## Use the local Python SDK

```python
from pathlib import Path
from time import time
from era.hosts.standalone_session import StandaloneSession

with StandaloneSession(config_path) as owner:
    owner.start("analyst-session", "research", str(Path.cwd()))
    owner.open_task("policy-review", "Check the retention period.", deadline=time() + 300)
    material = owner.query("policy-review", query="Which retention procedure applies?")
    # The worker now performs the task and supplies the actual outcome and journal.
    result = owner.submit_report("policy-review", outcome=outcome, result=answer,
                                 journal=worker_journal, publish=False)
    recorded = result["publication_receipt"]["report_recorded"]
```

Choose `publish=True` to request review of experience. Supply `experience_candidates` with the worker's observations. A recorded report can have zero admitted versions. Read `publication_receipt.decision`, `candidates` and `accepted_versions` before telling a second worker that new material is available. The admission decision belongs to that historical operation. Later revocation can prevent a new delivery.

## Connect a second client

Run one owner with `python -m era.hosts.network serve`. The client needs its own certificate and key, the owner's CA, and the HTTPS endpoint. The administrator grants its certificate fingerprint a client identity, namespace and permissions. A client with read permission can open tasks and request experience. Publishing requires a separate permission. Use a distinct administrative certificate to revoke a card. See the [certificate setup, client JSON and acceptance procedure](network.md).

For each mutation, retain the original operation ID. After losing the connection, request the stored receipt with the same identity. A receipt with an unknown outcome requires owner inspection. Replacing the grants file atomically changes permissions for subsequent requests.

## Diagnostics and recovery

When identifying a task's requirements, Era checks explicit lookup and delivery methods against the instruction. A polite request such as “Could you please find the shipment by tracking number?” specifies a method. A profile containing a tracking number by itself supplies no such instruction. If the encoder omits a recognized required method, the client receives `protocol_failure` at the `situation_encoding` stage.

When the initial query reports a protocol failure at `situation_encoding`, request recovery explicitly within the original active task. Keep the original query and budget unchanged.

```python
initial = owner.query(task_key, budget=2200, query="report")
failure = initial.get("availability") or {}
if failure.get("stage") == "situation_encoding" and failure.get("reason") == "protocol_failure":
    result = owner.retry_encoding(task_key, recovery_id="attempt-1")
    current = owner.query(task_key, budget=2200, query="report")
```

If the response was lost, repeat `owner.retry_encoding(task_key, recovery_id="attempt-1")` with that same ID. The original failure receipt stays in the journal. A successful recovery creates a new borrow. The original query now returns the current delivery after checking its validity. A query can finish a saved retrieval, but cannot start a new encoding attempt or infer an unsaved answer. Repeat `owner.clarify_address` with the original choice and clarification IDs if the choice was lost.

Check `owner.status()["unresolved_operations"]`. A `finalizing` operation still needs to finish the recorded selection. An unknown model outcome requires reconciliation or explicit interruption. Do not assign a new ID to bypass it. The setting `max_encoding_recoveries` defaults to one. Recovery preserves the deadline. On delivery of cards, `ready_to_execute=true` requires explicit evidence of complete coverage and approved versions. A card without coverage evidence gets `false`. Check availability and any outstanding questions before use. This flag cannot establish task success.

`python -m era.hosts.terminal_cli doctor --offline --config <config>` checks local readiness. Use the global option `--timings` before a terminal command to enable JSON timing records on stderr. Embedded hosts can enable the `era.experience.metrics` logger at INFO. Stage records share a hashed operation ID and include elapsed seconds and numeric counters where available. To interpret a remote error, use `era.hosts.session_contracts.recovery_advice(payload)` for the public code, recovery action and automatic retry permission.
