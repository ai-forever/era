# Maintain and consolidate a memory

The owner can request consolidation of selected, verified groups of cards. An ordinary query or a new chat does not start this process. The owner request identifies the learning root, namespace, source revisions, limits and deadline. [Русская версия](../ru/maintenance.md)

```text
python -m era.hosts.owner_stage_cli queue --stage condense --data-root <learning-root> --namespace <namespace>
python -m era.hosts.owner_stage_cli run --request <owner-request.json>
python -m era.hosts.owner_stage_cli start-background --request <absolute-owner-request.json>
python -m era.hosts.owner_stage_cli status --request <owner-request.json>
python -m era.hosts.owner_stage_cli cancel --request <owner-request.json>
```

Use the versions and hashes from the queue in `scope.arguments.selected_groups`. Bind `scope.arguments.stage_id` to an `operation_id` of the form `condensation_stage:<stage_id>`. A request covering the entire learning root must explicitly select that scope. Era revalidates the sources before writing a new revision. The journal records the decision and the source versions.

Manual and background execution claim the same source pair. `group_previously_claimed` means a claim exists and the conditions for re-evaluation have not changed. After completion, new verified practice or a changed policy can make the pair eligible again. Starting background work returns after the owner has journaled the request. Repeating an unchanged request reads the saved state. A changed request under the same ID is rejected.

Keep the original request. A `cancellation_requested` receipt records the request to stop, and `status` shows the eventual outcome. A model call interrupted in progress may end as `unknown`. Inspect the original receipt.

## Embed the owner in a host

### Reading the implementation

The following notes reflect the storage and executor architecture. The legacy `era/db.py` module was split into `era.storage` in the Postgres migration; the corresponding logic now lives in `era.storage.core_memory` and related modules.

| Source (original reference) | Implementation detail |
|---|---|
| `era.storage.core_memory` | MCP requests and the background ticker share a connection. A reentrant writer lock protects nested read-modify-write transactions, including concurrent reputation updates. |
| `era.storage.operation_records` | An outcome flag of 1 means verified and 0 means reported. |
| `era.storage.provenance_records` | Artifact provenance identifies the task that produced the experience. The harness evolution process excludes held-out exam tasks. |
| `era.storage.lifecycle_records` | The task journal preserves the evidence needed for a later review. The origin field distinguishes verified experience from hypotheses. |
| `era.storage.judge_records` | Each panel judgement identifies the model that issued it. |
| `era.storage.operation_records` | Task provenance records the client, project and session. |
| `era.hosts.autonomy_core` | The passport comes from `passport_view`. |
| `era.hosts.autonomy_tasks` | The executor runs the model selected in the agent's passport. Exams evaluate the model that the deployed agent will use. |
| `era.hosts.autonomy_tasks` | After the step limit, a final call with tools disabled returns the best answer available from the conversation. The run keeps its failure outcome. The evaluator can still check the answer against the task criterion. |

### Host interfaces

| Interface | Behavior |
|---|---|
| `era.hosts.query_practice.QueryPracticeBridge` | Attaches observations to a specific borrow and revision. The owner supplies a separate learning root, signing key and `learning_enabled=True` to permit writes. Call `close()` when finished. |
| `era.hosts.rpc_credentials` | Issues and validates expiring credentials bound to client, session, project and namespace. The network service uses mTLS for its clients. |
| `era.experience.heartbeat.start_ticker()` | Optional maintenance in the host process. Repeated starts return the live ticker. `ERA_TICKER=0` disables it. |

The ticker has its own empty authority context and finishes an in-progress tick before stopping. Call `ticker.stop()` at shutdown. A `False` return from `stop(timeout=...)` means the current tick is still running. A model-backed consolidation requires an explicit owner request.
