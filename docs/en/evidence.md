# Evidence, file revisions and generation exams

## Interpret a task in Bastion

By default, the FA and verifier read the original request independently. When their interpretations disagree, the FA sees both findings. It may select one eligible reading in full, seek missing context or reject the request. The worker’s clarification helps interpret the original text. It cannot change a WorkOrder, establish an observation or grant permission. The [network guide](network.md) describes how to answer. Solo uses the FA alone. Anarchy retrieves advice by relevance.

## Confirm conditions with host observations

An `ask` call can return eligible `slice.artifacts`, `slice.conditional_previews` that need an observation, or a `slice.clarification` with competing intents. The host can bind a tool result to `namespace`, `session_id` and `task_key` and submit a signed event. For an `observation_source`, configure the permitted tool and fact extraction rule in the session journal's `observation-bindings.json`. Era checks the signature, scope and extraction rule. Use the resulting event ID, or pass its signed JSON with `follow-up --observation-file <file> --query <question> --task-key <key>`. Without a host observation source, the worker can still investigate and describe its findings in the report. [Chat workflow](../../skills/era/SKILL.md)

## Independent readings

An ordinary Standalone address request uses two independent v4 encodings of the same fragments before card lookup. Neither role receives card data or the other answer. Agreement covers functional labels, obligations, coverage including deadlines, source identities and subtasks. A matching phrase alone cannot authorize a different card. A disagreement withholds the address. Exact agreement can lose recall when two readers phrase the same intent differently.

New profiles use "semantic" for both batch_fact_policy and task_fact_policy. Older profiles with missing settings use "host" for batches and "semantic" otherwise. The historical spelling "fields" now also requires two readings. Explicit "host" always requires signed evidence. Prior single-reader receipts remain historical. The diagnostic preview_batch does not create a borrow. See the [owner procedure](../ru/batch-preview.md).

For an explicit terminal question the two readers inspect eligible cards independently. They must agree on IDs, versions, body hashes and unique literal excerpts from both the question and the body. The shared default budget is twelve turns. An empty inventory costs no model calls. Local retrieval without a model requires a structured exact address.

## Establish task parameters from the task text

The only source of task parameters for this pass is the original instruction (`envelope.text`). Place mandatory input values there. `done_criteria` describes completion and a follow-up `query` selects material. Neither can establish a task fact.

When missing facts block an addressed card, the FA and verifier roles receive the original fragments and a field dictionary. Neither sees the target predicates, expected values or the other answer. Configure verifier separately for model diversity. If omitted it inherits the FA model. Each enabled domain takes up to two model calls, with separate domains for batch entities and ordinary fields. The calls use the owner's existing resource limits. A normal replay reuses the saved decision.

The owner checks both readings against the text, task scope, field types and exact source ranges. A conflict, missing owner or invalid graph cannot authorize a fact. The two readers can still agree on a wrong interpretation. The owner checks task parameters such as amounts, identifiers, transfer endpoints and declared permissions using the versioned dictionary. Unmapped fields and live resource state require host evidence. An instruction does not grant system access.

Use the canonical batch.serial predicate for an informational reference. Cards for actions must require that identity, batch.status and the corresponding signed string shipment.approved_serial or cancellation.approved_serial. The action and object must agree. Legacy bare identifiers have no implicit authority. Keep sensitive lookups on host-only settings. An unresolved current cancellation withholds the related reference across serial aliases. A renewed serial alone cannot clear it. Sign the identity first, then its status, then approval for that exact status observation. Renew approvals after status changes. Replay may withhold an old delivery without repeating model calls. Earlier evidence remains in history.

An explicit channel in constraint_evidence has a channel name, mode (required or forbidden) and a literal anchor in the action. Publish the equivalent structured constraint at the beacon. Republish reviewed legacy addresses to gain cross-phrasing matches. Upgrading does not rewrite memory. For declared.number, 1 and 1.0 compare equal. Ambiguous grouping requires clarification.

Declare the source of a required input as a predicate such as `source.file.id eq report.csv`, or use `in` to state allowed substitutes. An unmatched source cannot be assumed equivalent. A response with `partial_instruction` and `missing_coverage` gives only the covered steps.

## Reusing a decision

A receipt preserves the historical selection. Continued document reads check the grant, the document and its lineage. A neighbouring section's withdrawal does not erase the still-authorized section's history. A read-only excerpt does not authorize execution. Reusing an instruction checks the entire current plan and required dependencies. A withdrawal is scoped to the recorded material and version. Republication requires ordinary admission of a new candidate. To bar the content permanently, a separate content-level policy would be needed.

A legacy receipt containing the entire approved section and conditions may derive a verified read pointer, tied to the old receipt. If either is incomplete, request a new delivery. No legacy receipt is overwritten.

## Cite evidence for a card you applied

An application report records, for each card, whether its conditions were met. Every `met` or `not_met` needs evidence: a `journal` excerpt copied exactly from a tool result that the host captured for this task (or `file:<path>` for a captured file read). Quotes and line breaks must be the same as in the original output.

Only the host's captured tool results and fact projections count. Anything the worker wrote in its own report is not evidence. The independent verifier then reads the cited entries and confirms a card only when they link the work to that exact card version. A bare success is not enough: cite what shows the card's own rule was applied (for example the amount in minor units or the signing call), not only the confirmation code. Without that link the report stays `claimed`, and `claimed` practice does not count towards condensation or reputation.
## Compare a generation with its predecessor

Give each new generation an independent exam in its own environment and task class. Register exam exercises with `polygon.add_task(..., holdout=True)`. A shared harness change also needs working exercises with `holdout=False` for every active class.

The exam remeasures the previous generation by default. A host that guarantees an immutable external snapshot may supply its SHA-256 as 64 lowercase hexadecimal characters in `ERA_EXAM_INPUT_SHA256`. Any input change requires a new digest. Leave the value unset for mutable inputs without a snapshot. The ordinary executor binds file reads and directory listings to their revisions during comparison. Both sides can receive the saved reply for a repeated request to the same web address.

An external executor reading ordinary local files may give their complete canonical absolute paths in the JSON array `ERA_EXAM_INPUT_FILES_JSON`. The local filesystem must support change tracking. A file rewritten during the call can invalidate the comparison even if its final bytes match. For network paths, symlinks, mutable mounts, concurrent memory-mapped writes or external services, the host must supply a guaranteed immutable snapshot. The release is held when the inputs cannot be shown comparable.

For exercises using a criterion such as `field=value`, literal `false` and `unknown` can themselves be the correct value. Acceptance considers confirmations, past states, contradictions and corrections.

## Read files across pages

`files_list(path)` returns `entries`, `complete`, `next_offset` and `revision`. A default page has up to 30 entries. For another page, pass the previous `revision` with its `next_offset` as `offset`. Both `files_list` and `files_read` require a revision for a nonzero offset. If the source changes, start again with a fresh first page. The ordinary executor carries the revision forward automatically. If the same excerpt appears in reads of different revisions, cite the particular `journal:N` event. Older integrations can explicitly use `files_list(path, offset=None)` for the former full-list format.

## Interpret learning and settings

An artifact's practical weight takes one vote per worker identity. If the same identity has a verified success and failure, its failure counts. With U positive and F negative votes, the weight is `(1 + U) / (2 + U + PRACTICE_FAILURE_WEIGHT × F)`. The default failure multiplier is 2. The owner can set another finite value greater than 1.

Retrieval considers the active action after a prohibition, the subject of each instruction and equivalent durations, including Russian time units. A time match for another subject cannot resolve an explicit conflict for this subject. A missing fact can trigger clarification.

For an invalid persisted numeric override, settings inspection and execution both use the same validated default. For example, a legacy fractional `POLYGON_RUNS=2.5` resolves to the default 2. `invalid_override` identifies that stored value for correction. Reading it preserves the original database record.

## Text evidence in v4

A grant must directly concern the permit. An application, a hypothetical or expired grant, or generic access cannot establish it. An explicit source, intermediary or excluded endpoint cannot serve as the destination. A replacement can invalidate an older identifier even when the model omitted the newer claim. Conflicting unqualified identifiers do not select a winner.

The owner checks complete monetary expressions, including a sign or currency separated by ordinary or nonbreaking spaces or a line break. Parentheses denote a debit. Supported thousand and million multipliers apply to the whole number. A bound, range, ambiguous separator or incompatible currency cannot establish equality. Only complete source fragments can be cited. At a line break inside an amount the owner reconstructs the span from the original text.

The same checks apply to v1 and v2 proposals. A completed interaction can return the original receipt without making a new decision. An earlier text policy cannot prove a fact for a new selection. These checks cover supported Russian and English constructions. They cannot establish real-world authorization or eliminate all interpretation errors. Use a host observation when actual authorization or state is required.
