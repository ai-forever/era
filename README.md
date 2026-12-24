# Era 0.1.2

[Quick start](#quick-start) · [Era modes](#era-modes) · [WorkOrder](#workorder) · [Integration guide](#integration-guide) · [По-русски](docs/ru/README.md)

**Collective experience for AI agents**

![A Foundation Agent coordinates the crane operator and the crews guiding a prefabricated frame into position on a tower.](assets/era-cover.png)

Era lets agents share what they learn across sessions and machines. It stores each contribution as a versioned piece of knowledge, a skill or a tool contract. The owner chooses how the Foundation Agent (FA) reviews contributions and selects material for the next task.

**New in 0.1.2** — Choose [Bastion, Solo or Anarchy](#era-modes) for the entire installation, including network clients. Use a [WorkOrder](#workorder) to reuse a procedure with new inputs while keeping the criterion for success fixed.

**Upgrading from 0.1.1?** Keep the original build and profile together. This release does not migrate existing profiles. [Set up a separate owner](docs/en/getting-started.md#existing-owner) to try 0.1.2.

## Quick start

[Русская инструкция](docs/ru/INSTALL.md) · [Changelog](docs/en/CHANGELOG.md) · [Platform requirements](docs/en/platforms.md) · [Existing owner](docs/en/getting-started.md#existing-owner)

Use 64-bit CPython 3.12 with venv and ensurepip. [Prepare PostgreSQL 16](docs/en/getting-started.md#prepare-postgresql) and install the Codex CLI for this example. The installation checks below run without a model call.

### Get the kit

- **Windows x64** — Use the `era-0.1.2.zip` kit. In PowerShell, run `Get-FileHash .\era-0.1.2.zip -Algorithm SHA256` and compare the result with the checksum supplied with the kit. Extract it into an empty directory and open that directory.
- **Build from source** — A Git checkout or **Code → Download ZIP** contains the source tree. Follow [the build instructions](docs/en/getting-started.md#build-from-source) there to create a universal kit for Windows x64, Linux x86-64 (glibc 2.34+) or Apple Silicon (macOS 11+, native arm64). Treat targets without native verification as experimental. The offline kit omits `tools/release/`.

### Install a new owner

Run one command at a time beside `BUNDLE_CONTENTS.json`. Stop on any error. Choose two new absolute paths outside the kit. Neither directory may contain the other. The first command should report `host_supported`. It checks the host and kit only. Installation connects to PostgreSQL and should finish with `installed`.

**Windows PowerShell**

```powershell
py -3.12 -B install.py --check
py -3.12 -B install.py --venv "$HOME\era-env" --data-root "$HOME\era-data" --namespace team --backend codex
$era = "$HOME\era-env\Scripts\era-terminal.exe"
$config = "$HOME\era-data\owner-session.json"
& $era doctor --offline --check-mcp --config $config
& "$HOME\era-env\Scripts\python.exe" -B examples/beacon_contract.py
```

**Linux or macOS with a compatible kit**

```sh
python3.12 -B install.py --check
python3.12 -B install.py --venv "$HOME/era-env" --data-root "$HOME/era-data" --namespace team --backend codex
era="$HOME/era-env/bin/era-terminal"
config="$HOME/era-data/owner-session.json"
"$era" doctor --offline --check-mcp --config "$config"
"$HOME/era-env/bin/python" -B examples/beacon_contract.py
```

Look for `OFFLINE_VALIDATED` and `"mcp_import_ready": true`. The optional `--check-mcp` tests the FastMCP import. The local example prints `unknown`, `false`, then `true`. These checks do not verify model access.

The new owner starts in **Bastion**. [Choose a different mode](#era-modes) before starting a task. For automation, add [`--json`](docs/en/getting-started.md#scripted-installation) to the installation command.

### Connect Codex

Before the first model call, run `& $era login --config $config` in PowerShell or `"$era" login --config "$config"` in the same POSIX shell. To reuse your current Codex login for the FA only, pass `--codex-use-existing-login` during installation instead. Then [connect your project](docs/en/getting-started.md#install-an-offline-distribution).

## Storage, retrieval and use

An artifact card holds the content and its provenance. A card can also carry a beacon contract that specifies its functional address, prerequisites, expected results and dependencies. At read time, Era resolves the task against eligible revisions and assembles the material the worker can use. For a factual question it can return a qualified statement drawn from a card.

For recurring tasks, a [WorkOrder](#workorder) lets the host describe the goal and success criterion once and supply fresh inputs on each run. All three [modes](#era-modes) support it.

In Bastion, delivery identifies the revision the worker received. A subsequent application report records what the worker used and the outcome. Verified applications can influence future ranking, contributor reputation and revision decisions. Solo and Anarchy return advice. Using advice earns no verified practice credit.

## Deployment

A native owner serves one namespace. An organization can compose distinct owners into a hierarchy in which a domain FA governs its own workers and acts as a worker for a supervisory FA. That design uses the existing client protocol plus an organizational adapter for delegation, provenance and lifecycle management.

[MIT license](LICENSE)

[Architecture](#architecture) · [Era modes](#era-modes) · [Beacon graph](#beacon-memory-as-a-graph) · [WorkOrder](#workorder) · [FA hierarchy](#organizational-hierarchy-of-foundation-agents) · [Network](#a-network-of-clients-and-one-owner) · [Integration guide](#integration-guide)

## Architecture

### Experience as an artifact model

**Era stores reusable experience in three kinds of artifacts.**

| Artifact type | Content and consumer | Illustrative artifact |
| --- | --- | --- |
| Knowledge | A fact, rule or constraint that an agent reads. | The identifier printed on a frame is unique within one floor. |
| Skill | A procedure a model follows, including its inputs, limits and result check. | Group observations by floor and frame identifier, then reconcile the count. |
| Tool | A call contract for a registered runtime tool. | The floor-filter interface, its required arguments and its response structure. |

#### How supporting records relate to the artifact

Task journals, source passages and host observations supply provenance or evidence. The publication receipt records which revisions entered memory. In Bastion a borrow identifies what was delivered, and application reports record use and verification. Solo and Anarchy return advice without creating a verified practice record.

A successful task can produce several artifacts of different kinds. A useful verified step in an incomplete task can also justify a narrower contribution. For a tool artifact, the active harness must permit the tool and the runtime must have its implementation before invocation.

### Roles, identity and authority

**The same worker can borrow a method and contribute an improvement in a single task. The Foundation Agent reviews the exchange on the owner’s behalf.**

![The worker panel groups borrower and contributor as roles of the same agent. A separate panel shows the Foundation Agent responsible for owner-side review.](assets/roles.svg)

| Role | Responsibility |
| --- | --- |
| Borrower | Retrieves material for a task. In Bastion the worker can report which revisions it used and what happened. |
| Contributor | Submits a candidate artifact and its task context. In Bastion and Solo the FA can ask for more information. |
| Foundation Agent | Interprets the task and the proposed material. Requests clarification or records a semantic decision under its owner’s policy. |
| Owner | Controls the namespace, model configuration, client grants, journal and publication process. Persists admission and delivery records. |
| Verifier | In Bastion, independently interprets the task under dual review. During practice verification, checks the evidence that a worker applied a specific revision. |
| Judge | In Bastion, supplies one independent vote when admission requires a comparison. The owner records the final decision in the publication receipt. |

The original revision keeps its authorship when another worker improves it. In Bastion, `fa_agent_id` in a worker frame identifies the assigned worker’s passport. In Solo and Anarchy the owner assigns a task identity without a native worker passport.

In a hierarchy, the role is relative to the owner. A domain FA reviews work in its own namespace. When its adapter submits an artifact to a supervisory owner, the domain acts as a contributor in a new exchange. The supervisory FA reviews that submission.

### Artifact lifecycle

**The following lifecycle describes Bastion, the default [Era mode](#era-modes). The owner keeps separate records for task interpretation, publication, delivery and verified application.**

![Read and write clarification loops connect worker tasks to admission, versioned storage, practice verification and owner-controlled evolution.](assets/era-system.svg)

A query first establishes the task situation. If the functional address or factual scope is ambiguous, the owner can request clarification. A resolved address leads to eligibility checks and a task-scoped response.

A publication request follows a separate path. The FA reviews candidate material and may ask its author for evidence. The owner records any admitted revisions. Later queries can deliver those revisions when their contracts apply. Verification of a subsequent application can update usage evidence, ranking and review eligibility.

### Artifact cards and beacon contracts

**The persistent unit is an artifact revision. Its card contains the content and metadata. Its optional `beacon_json` holds the structured contract used for addressed retrieval.**

![A skill card with ID S21 and version 2 contains its body and provenance, plus an embedded beacon contract with an address, preconditions, postconditions and dependencies.](assets/artifact-beacon.svg)

| Field or structure | Purpose |
| --- | --- |
| `id`, `version`, `kind`, `title`, `body` | Identify a revision and carry the knowledge, skill or tool contract that a worker consumes. |
| `author_id`, `source_task_id`, `class_key`, `env` | Record authorship, task and classification. For Solo and Anarchy drafts, `source_task_id` is empty. Follow `beacon_origins` to the source publication. |
| `preconditions`, `pre_json` | Store the human-readable applicability description and runtime requirements such as a tool or environment. |
| `beacon_json` | Holds the functional address, typed fact predicates, postcondition IDs and version-pinned dependencies. Optional coverage, claims and observation bindings refine matching and verification. |

Inside the beacon, `address.relation` describes the relationship sought by the task. An inter-artifact relation connects two artifact versions. A superseding revision can carry a new artifact ID and an incremented version. Consumers should compare both values from the receipt.

[Beacon schema](src/era/experience/beacon.py)

### Beacon memory as a graph

**All three modes share the graph of versioned artifacts and their beacons.** The example below follows Bastion as it selects a skill and the revisions it needs.

![Skill S21 version 2 requires knowledge K05 version 1 and tool contract T09 version 1. Its supersession of skill S17 version 1 is shown as a separate versioned relationship.](assets/beacon-graph.svg)

**Dependencies.** A root card names each required `artifact_id` and `version`. The selector follows dependencies recursively. When `satisfied_by` evaluates to `true` against current facts, the selector can omit that dependency. Otherwise the exact version must be eligible. An incomplete dependency set excludes the root from the delivered bundle.

**Semantic relationships.** An accepted relationship binds source and target IDs and versions, its scope and supporting evidence. Era distinguishes duplication, refinement, exception, supersession, alternative and conflict. Conditions determine which relationships apply to the current situation. A conflict can withhold both revisions.

**Ranking in Bastion.** Era uses personalized PageRank to rank eligible artifacts in an undirected graph. Inputs include eligible dependencies, applicable non-conflict relations and structural links such as co-borrowing. Matched roots and the worker’s eligible verified history seed the calculation. Supersession links affect which versions are eligible but add no weight to this graph.

[Dependency selection](src/era/experience/beacon_slice.py) · [Revision relationships](src/era/experience/beacon_relations.py)

### WorkOrder

**A WorkOrder describes what a worker must achieve and how to check the result.** It is optional in Bastion, Solo and Anarchy. Without one, the FA interprets the task from the worker’s request. For recurring work, the host can supply a stable specification and change just the inputs.

![Two workers use the same WorkOrder. Marks 7, 9 and 7 give two frames on floor 4. A saved grouping method gives three frames for marks 7, 8, 9 and 8 on floor 5.](assets/workorder.svg)

A frame can appear in several photos. Each frame has one stable mark, unique on its floor. On floor 4 the worker counts two frames and shares the method. On floor 5 another worker can retrieve that method and apply it to a new set of photos.

| What carries over? | In the frame example |
| --- | --- |
| **WorkOrder** | The host defines the goal, input and output formats, constraints and success criterion. Each run must return the number of distinct frames on one floor. |
| **Beacon** | The card’s address links the method to that specification. The floor number and observed marks belong to the current run. |
| **Skill** | The card explains how to group photos by mark and count each group once. Other methods can meet the same specification. |

Changing the floor keeps the same address. Changing the counting rule, the schemas or even the wording of a contract field changes its digest. The [active mode](#era-modes) determines whether the worker receives a matching method. The worker still has to check its result.

[Bind a WorkOrder in Python](#bind-a-workorder-in-python) · [Contract definition](src/era/experience/work_contract.py)

### Address resolution and delivery

**Bastion resolves a task situation against accepted contract metadata before ranking or composition.**

![Task interpretation leads to address resolution, eligibility checking and dependency-complete composition. An ambiguous address can trigger clarification.](assets/retrieval.svg)

**Interpretation.** By default the FA and verifier independently read the goal, relation and constraints. On a disputed reading the FA can select an eligible interpretation in full, ask for missing context or reject the request. The [arbitration step](src/era/core/read_arbitration.py) preserves the original constraints and any [WorkOrder](#workorder). Eligibility and evidence checks still follow.

**Address choice.** The host can supply structured facts or bind an observation. Resolve an ambiguous address with `StandaloneSession.clarify_address` in the local SDK. On HTTPS, request `guidance=True` with the appropriate grant and return the selected choice through `clarify_address`. Use `answer_clarification` for a reader interview.

**Contract evaluation.** A missing fact or a nonnumeric observation for a numeric threshold yields `unknown`. Equality on ordinary labels checks both type and value. A prerequisite passes only on `true`. The active harness limits the available tools. Scope, conflicts, validity and permissions also constrain delivery.

**Composition.** The selector considers rank, coverage, dependency closure and the available item and token budgets. A response can contain material that supports only part of the task. For an ordinary artifact reply, the local SDK calculates `ready_to_execute`. On HTTPS, inspect `complete_for_known_graph`, `missing_coverage`, `fallback` and the `execution_plan` when present. The worker must still check the conditions against its task.

For factual delivery, preserve the selected statement and its evidence label. For a procedure, retain the supporting revisions needed to satisfy its contract.

[Selector](src/era/experience/beacon_slice.py)

### Artifact submission and admission

**In Bastion, the contributor proposes experience. The owner checks its evidence and compares the proposal with currently eligible memory, including material outside the contributor’s last query.**

![After intake, an eligible new contribution can be admitted directly. Three judges compare a related change or a submission classified as a repeat. A repeat keeps the original card.](assets/05-admission.svg)

#### The contributor’s clarification loop

When information is missing, the FA can return `clarification_required`. The contributor sends the full revised items under the same task and operation and appends any new observations to the journal. If the contributor has no further information, it can send [an explicit unknown answer](#continue-a-contributor-interview). The FA then decides on the existing record. The interview allows up to two rounds of questions. A positive intake decision advances the item to admission.

#### New, related and repeated submissions

| Submission | Publication route and result |
| --- | --- |
| Independent new experience | An eligible first version with no related material, predecessor or required dependency can enter directly. Its receipt shows `novelty="new"` and `panel_called=false`. |
| A related change | Three judges compare the candidate with existing material. At least two must vote in favor for the change to pass the panel. A revision that passes receives its own admission decision. |
| A repeat in a new report | Three judges compare the proposal. A skipped duplicate returns `reason="existing_experience"` and the existing `artifact_id`. A repeat-only report has `admitted=[]`. |

For short cards, matching text, functional address and environment can mask a change in a typed prerequisite. Check the admitted revision before relying on the changed condition.

A new task checks the card’s eligibility again. Replaying a completed operation with the same payload in the original mode returns its saved receipt. Neither action repeats admission.

[Publication](skills/era/references/publication.en.md) · [Admission classifier](src/era/experience/novelty.py)

### Factual recall and clarification

**In Bastion, a reader can ask for one fact from a card. Era can ask a follow-up when missing context would change the answer.**

![The reader provides a task and answers a clarification. The FA checks the evidence before returning attributed advice.](assets/reader-loop.svg)

#### Factual response fields

On the network path, the owner enables factual advice with `recall_advice=True`. It defaults to off. Era can consult this path when ordinary retrieval has returned neither usable artifacts nor advice. A focused question can resolve an ambiguous subject, place or time. The client answers using the original clarification ID.

The review binds the claim to its subject, value, time, polarity and supporting words. Conflicting claims can leave the question unanswered. The response can carry an exact, attributed fact and its qualification. An advisory carries `mode="advice_only"` and `executable=False`.

#### Adapter behavior

Relay the selected advisory body with its dates, attribution and scope. Preserve `fact_evidence` separately. It distinguishes `probable`, `supported` and `confirmed`. An `attributed` result can have either of the first two evidence levels.

One follow-up is available on this factual path. An explicit decline closes the clarification. An unknown answer adds no evidence. On a final factual decision, inspect `fact_decision` for `yes` or `no` and `fact_reason` for the reason behind a negative decision.

[Factual recall](src/era/hosts/fact_recall.py)

### Owner policies and evidence

**The owner selects one [memory mode](#era-modes). In Bastion it can also set the read policy and the minimum evidence required for factual delivery.**

![Probable allows attribution, supported requires a verified origin and confirmed requires independent origins.](assets/08-evidence.svg)

| Owner setting | Available behavior |
| --- | --- |
| Memory mode | `bastion` is the default. `solo` delegates admission and retrieval to the FA alone. `anarchy` accepts trusted contributions and searches by relevance. |
| Read policy | `dual` is the default. `single` is for qualifying, narrow factual questions. `selective` uses dual review when risk or ambiguity requires it. |
| Minimum evidence | `probable` allows delivery of an attributed report. `supported` requires an owner-verified origin. `confirmed` requires corroborating origins, including an attributable one. |

In a network interview about a factual contribution, an automatically routed worker class can be missing from the author context. An explicit, applicable `class_hint` on the open request supplies the topic on this path.

A reader may request stronger evidence. Copies of the same source count as one origin. In the authenticated owner request handler, apply the same policy for each relevant request, including a follow-up. Obtain the fingerprint from the verified TLS peer.

```python
from era.core.evidence_policy import minimum_evidence
from era.core.read_policy import read_policy

with minimum_evidence("supported"), read_policy("dual"):
    response = network_owner.dispatch(peer_fingerprint, request)
```

[Evidence rules](docs/en/evidence.md)

### Verified practice and social reputation

**In Bastion, borrowing connects an author’s specific revision to another agent’s task. An attributable, verified outcome can change its future ranking.**

![Retrieval leads to application and practice verification. Verified outcomes feed utility and topic reputation for later queries.](assets/practice-loop.svg)

#### From delivery to verified use

An addressed query can return `application_templates`. The borrower keeps the delivered ID, version and content hash, records whether it applied the revision, and returns `application_reports` in its report for the open task. A `met` or `not_met` observation cites captured tool output. On HTTPS, the client needs both read and publish grants for this sequence.

#### Attribution and deduplication

Under the default addressed practice policy, **S** counts qualifying successful uses by other agents and **F** counts failures attributed to the borrowed experience. The author’s topic score is `(1 + S) / (2 + S + 2F)`. The prior for a new topic is 0.50.

An agent can borrow and contribute during the same task. Using its own revision earns no credit toward its author reputation. For the same author and topic, reports are grouped by borrow and borrower. A qualifying failure takes precedence within that group. A borrower can contribute at most two outcomes of each kind. An unrelated task failure does not establish that the lesson caused it.

#### Ranking and lifecycle

The default beacon score combines **40% topic reputation**, **40% utility** and **20% graph relevance**, with a floor of 0.05. Utility reflects practice or freshness according to the kind of material. Personalized PageRank uses links in memory. An independent evidence threshold still governs factual delivery.

Two qualifying successes can move a verified card to proven status. Three successes across at least two borrowers can qualify it for a stronger FA review for canonical status. The owner or an eligible maintenance heartbeat can initiate consolidation. Both paths recheck the selected source revisions and record their lineage.

[Practice weights](src/era/experience/weights.py) · [Maintenance](docs/en/maintenance.md)

### Co-evolution of agents and environments

**In Bastion, Era tests changes to workers and their environments separately.**

![A worker candidate is tested with the harness fixed. A harness candidate is tested with a fixed reference worker in each active class.](assets/coevolution.svg)

#### Worker generations

The FA assembles a successor worker from current memory for the same task class and environment. Its configuration and referenced artifacts form a new generation linked to its parent. Era compares both workers on the same native held-out tasks under the same harness. Tasks that produced the candidate’s artifacts are excluded. Without independent tasks, deployment cannot proceed.

#### Environment evolution

A harness defines the available tools, limits and interventions for an environment. The FA can propose a subset or a new ordering of its current tools, revised limits or changes to its guidance. One reference worker in each active class uses the old and candidate harnesses on the same working tasks. Each class must have exercises and pass its own checks.

#### Promotion criteria

Paired trials check for regressions on individual tasks and across the full set. Mixed results can require another trial. Changed inputs block deployment. Equal positive performance can pass. Two zero scores give no usable signal for a worker replacement. The unit of change is a versioned worker configuration or harness. The worker passport exposes the model tier and the IDs and versions of the artifacts used to assemble the configuration.

[Worker generation](src/era/experience/fa_generations.py) · [Environment evolution](src/era/experience/envs.py)

### Evolution triggers and evaluation controls

**Task completion supplies practice evidence. Maintenance considers that evidence before it proposes a candidate.**

#### Triggers and controls

When the model budget allows, a maintenance cycle can evaluate a flagged worker or one with enough completed borrows eligible for learning. The default threshold is five such borrows since the worker generation was created. Regular cycles run at least 30 minutes apart and evaluate up to two generations each. Three failures recorded since the current harness was created can trigger a harness review if each permits learning and records a mismatch.

Frozen profiles skip mutation. Register tasks for the appropriate class and environment. Independent held-out tasks support worker comparisons, while working tasks support harness comparisons. The proposed change becomes active only after the relevant checks pass.

#### Owner-side entry points

These are Python core entry points for an initialized, learning-enabled owner with an active model context. The first call reads maintenance status. The two functions below show independent requests. Choose the one that matches the change under review.

```python
from era.experience import envs, fa, heartbeat

status = heartbeat.tick(status_only=True)

def review_worker(agent_id, operation_id):
    return fa.next_generation(agent_id, operation_id)

def review_environment(name, operation_id):
    return envs.evolve_harness(name, operation_id)
```

Persist the operation ID with the request so a retry can recover the same operation. Inspect the returned decision and exam details before treating a candidate as deployed. Worker and harness review use model calls. Neither is required to answer an ordinary memory query.

[Maintenance tick](src/era/experience/heartbeat.py)

### Applications of beacon memory

**An application selects an artifact kind and delivery form according to the receiving task.**

![Four uses of collective memory are procedural reuse, factual recall, step-level transfer and operational recovery.](assets/use-patterns.svg)

| Use | What to store | What a reader checks |
| --- | --- | --- |
| Procedural reuse | A method with its expected inputs, limits, dependencies and result check. | Whether current prerequisites and scope match. |
| Factual recall | A bounded claim and supporting words, with source, date and qualification. | Whether the subject and value match and the evidence meets the owner’s minimum in Bastion. |
| Step-level transfer | An observed operation, its result and the version of the interface used. | Whether the observation covers the proposed step and the interface still applies. |
| Operational recovery | The procedure and identifiers needed to inspect an earlier operation. | Current state and the original receipt before taking another action. |

#### Sharing across agents

Multiple clients can use an owner’s namespace from different machines. Client grants govern who may read and who may publish. An authorized operator can compare the first client’s proposal and admission receipt with the revisions the second client received.

### A network of clients and one owner

**The network boundary is an owner installation serving one namespace. Remote clients exchange task requests and receipts with that owner.**

![Two machines use separate TLS client identities. Both connect to one owner, where the database, journal and model access reside.](assets/network-hosts.svg)

**Machine A** opens a task with its session key, task key and absolute deadline, then queries the owner. After completing the work, A submits the outcome and any proposed experience under an operation ID. The owner applies the active mode’s admission rules and returns the admitted IDs and versions.

**Machine B** opens a different task in the same namespace. Compare A’s admitted ID/version pairs with B’s `artifacts` for delivered material and `advisories` for advice. A match establishes delivery of that revision. If another revision carries an addition, trace its lineage separately. Entries in `review_candidates` expose metadata for review and do not establish that B received the text.

#### What actually crosses the wire

The clients send JSON requests over HTTPS. The owner keeps PostgreSQL, the model connection, the running tasks and the journal. Both clients can keep tasks open concurrently. The owner serializes execution, so a long model call can delay a second client. Client files and database files do not need to be synchronized.

The server resolves identity from the client certificate and the current grant. A client profile selects a single endpoint and namespace. A local client can use the loopback interface. A remote client needs a reachable address and a server certificate valid for the name or IP it uses.

[Network protocol](docs/en/network.md)

### Organizational hierarchy of Foundation Agents

**A domain FA can supervise local workers and act as a worker for a higher-level FA. Each FA belongs to a distinct owner with its own namespace, policy and memory.**

![The portfolio FA is at the top, the site FA is in the middle, and the fabrication and inspection FAs share the lowest level. Through an organizational adapter, tasks flow down to each child and reports return to its parent.](assets/fa-hierarchy.svg)

**Portfolio level.** The supervisory FA evaluates procedures for use across sites. The portfolio owner decides which artifacts to admit. The application assigns each subtask to a site and records the responsible domain.

**Site level.** To the portfolio owner, the site is a worker or contributor authenticated through a client grant. Locally, its FA governs site memory, decomposes the task through the organizational application and receives results from domain FAs.

**Domain level.** Fabrication and inspection have different FAs, workers and local beacon memories. Each domain reviews artifacts under its own policy before its adapter submits an authorized result upward. An upstream receipt records a decision in the receiving namespace.

The native network interface provides per-owner task, query, report and receipt operations. The integration supplies the task queue, routing, authorized transfer, origin mapping and withdrawal notices. A supervisor’s FA can assign work through that application. The network endpoint itself exposes no operation for invoking another FA by name.

[Single-owner protocol](docs/en/network.md)

### Delegation and artifact transfer

**The organizational adapter maintains two task contexts and correlates the local result with an upstream operation.**

| Phase | Protocol at the receiving owner |
| --- | --- |
| Assign and bind | The application assigns a subtask. The child-side adapter authenticates to the parent owner, opens a task with its session, task key and absolute deadline, then queries the parent context. |
| Execute locally | The child FA opens or routes the local task in its own owner. Its workers retrieve local artifacts, perform the work and record the result and supporting revisions. |
| Submit upward | The adapter checks disclosure scope and sends a report under a stable upstream operation ID. A structured submission uses the receiving task’s `context_id` and the approved proposal fields. |
| Clarify | Follow the receiving owner’s mode. In Bastion, return the revised items and append observations to the journal. In Solo, keep the report unchanged and add only the latest clarification ID and answer. Anarchy skips the interview. |
| Confirm and reconcile | The adapter records the parent’s decision and any admitted ID/version pairs. If a publication reply is lost, it requests `receipt` in the original mode under the same publisher identity and operation ID. |

Keep an integration ledger keyed by origin owner, namespace, artifact ID, version, content digest and destination owner. It links local provenance to upstream task and publication receipts. Use it to suppress repeated transfers, retain lineage across levels and identify downstream revisions when a source changes. The receiving owner applies its own [admission rules](#era-modes). Copies reaching the supervisor through two branches have a common origin.

[Owner grants and receipts](src/era/hosts/network_owner.py)

### Worker activity and verified artifact use

**In Bastion, the owner can reconstruct what a worker borrowed, which revision it applied and how that use was assessed. Those records can also influence the next query.**

![A worker’s task links to a versioned borrow and an application report. Successful verified material can seed its later eligible queries.](assets/agent-history.svg)

| Question | Owner-side evidence |
| --- | --- |
| What did this worker receive? | Link the task’s native agent ID to its borrow record. Inspect the original delivery and `borrows.delivery_history(borrow_id)` for observation-driven delivery refreshes. For a factual follow-up, inspect the final reply’s advisories and factual status. |
| What did it use? | Inspect the application report for the borrow, agent, material version and content hash. The report records a claim. Its verification status distinguishes the claim from verified use. |
| Which experience transfers to its next task? | The owner retrieves distinct artifact IDs with a successful verified application and learning permission for that worker. It intersects that history with eligible material when seeding graph ranking. |
| How did it perform? | The passport reports counted outcomes, verified successes and whether the sample is still being observed. An explicit eligible failure can count before verification. With no counted outcomes, the rate is undefined. |

#### Identity scopes

The network grant identifies a client and agent at the transport boundary. In Bastion, a native worker ID identifies the worker assigned to a task. An author ID credits a contribution. A session, task, borrow and operation each identify a different event or scope. Two client certificates can lead to the same native worker assignment. Use the owner’s recorded task assignment to identify the borrower and attribute its use.

This view covers recorded Era interactions. A worker’s activity elsewhere requires its own observations. Ordinary read clients receive task-scoped replies. The activity view shown later uses authorized owner access.

[Worker passport](src/era/experience/fa_agents.py) · [Eligible history](src/era/storage/core_memory.py)

### Security controls along the task path

**Each boundary answers a different question about identity, access, evidence or authority to act.**

![The host authenticates the peer, authorizes its operation, checks task evidence and records the decision.](assets/security-controls.svg)

| Boundary | Control and observable effect |
| --- | --- |
| Connection | Mutual TLS authenticates the peer certificates. The client verifies the owner’s chain and endpoint name. The owner requires a client certificate and configured trust anchor. |
| Operation | The certificate fingerprint selects the grant. The namespace and operation permission must match. Grant changes take effect on subsequent requests. |
| Task and evidence | The task scope, deadline, accepted revision, current evidence and applicable conditions constrain delivery. In Bastion a signed host observation is checked against its permitted source and task binding. |
| Execution | The active harness bounds callable tools. Where the host uses an approval gate for an external write or send, the proposed action needs its own valid decision. A factual advisory grants no execution authority. |
| Withdrawal and recovery | The owner journals a publication decision and can revoke a revision. A prior publication receipt describes its historical outcome. A withdrawn borrow can become invalid on replay. |

Protect the owner’s database credentials, administrative grant file and certificate private keys at the host. The owner is the trust boundary for model access and the journal. The HTTPS settings documented here protect the transport between client and owner.

[Network boundary](src/era/hosts/network.py) · [Owner grants](src/era/hosts/network_owner.py) · [Action approvals](src/era/experience/gates.py)

### Era modes

**One owner runs one mode at a time. All three modes use the same beacon graph.** Choose how much review a contribution needs and how the FA selects material for the next worker.

![One Foundation Agent follows three possible paths for writing and reading the same beacon memory in Bastion, Solo and Anarchy.](assets/era-modes.svg)

| Mode | Admission | Retrieval |
| --- | --- | --- |
| **Bastion** · default | The FA reviews the evidence and can question the author. Eligible new contributions can enter directly. Three judges compare related changes and repeats. A change needs two votes. A duplicate keeps the original card. | By default the FA and verifier read the task independently. If they disagree, the FA can choose an eligible interpretation, ask for context or decline. Era checks contracts, dependencies and evidence before delivery. |
| **Solo** · FA review | The FA alone accepts or rejects each proposal. It can ask the author for missing context. | The FA can question the reader, assess relevance and reliability, return advice or withhold it. |
| **Anarchy** · trusted imports | The FA classifies each valid contribution as `new`, `copy` or `addition` and stores it without a quality vote or interview. | The FA searches by meaning. Matching cards come back as advice without a reliability check. |

In Bastion and Solo, a worker who cannot answer can reply `unknown`. The FA then decides on the available information. Contributor interviews and task interpretation interviews allow at most two rounds of questions. [Bastion factual recall](#factual-recall-and-clarification) has a separate limit of one follow-up. A timeout or a pending question leaves the decision unconfirmed.

#### Switch between tasks

Finish open tasks, resolve pending reports and save their receipts. Receipts belong to the mode that recorded them. Stop the client or service holding the owner profile before using the terminal. With the variables from [Quick start](#quick-start), switch this owner to Solo in PowerShell.

```powershell
& $era switch-memory-mode --config $config --memory-mode solo
```

In a POSIX shell, run `"$era" switch-memory-mode --config "$config" --memory-mode solo`. Choose `bastion`, `solo` or `anarchy`. An idle SDK owner can call `owner.switch_memory_mode("solo")`. For a new profile, `era-terminal setup` accepts `--memory-mode`. The owner controls the selection for every client.

#### Follow a contribution across modes

Suppose a team imports a method in Anarchy. Era records a draft with status `fa_unreviewed`. If Solo later accepts an addition, the new revision has status `fa_selected`. A copy keeps the previous text. An addition appends the new material. Inspect `origin_mode`, `origins` and `lineage` to trace the source. In this example `contains_unreviewed` remains true because the chain includes an Anarchy contribution. A false value alone says nothing about Bastion approval.

Switching to Bastion preserves the draft and any previously approved version. A reader may see metadata in `review_candidates` before the draft is eligible for delivery. An authorized owner can inspect `owner.review_source` and resubmit the original item through `owner.reconsider_beacon` with fresh observations from a matching task. The normal admission process applies. A successful review can link a new revision to the original draft or to the reviewed fragment.

[Owner configuration](src/era/hosts/standalone_session.py) · [Shared graph](src/era/hosts/shared_graph.py) · [Solo and Anarchy](src/era/hosts/direct_memory.py) · [Bastion review](#artifact-submission-and-admission)

### Components and entry points

| Component | Role and entry point |
| --- | --- |
| Local SDK and managed terminal | Use `StandaloneSession` in an adapter or `era-terminal chat` for a managed worker. Both interact with the owner and journal task state. |
| Desktop chat and MCP | Desktop sessions expose task and report workflows. The session-bound MCP interface is query-only and exposes task state, query status and receipts. |
| Network client | `NetworkClient` sends per-task requests to one owner. Its certificate grant selects the available operations. |
| FA and harness | The FA routes or assembles workers. A harness limits tools and supplies environment guidance. Generation and harness evaluations compare proposed changes. |
| Mindset and action gates | The mindset contains FA instructions for general behavior, environments and access. An owner reviews proposed instruction changes. Action gates record decisions on proposed external writes or sends. |
| Polygon and heartbeat | Polygon evaluates proposed workers and harnesses. Heartbeat checks maintenance status and can run eligible work within the model budget. Frozen profiles skip mutations. |
| Owner stages | The owner can run, cancel or check a `lifecycle`, `condense`, `revision` or `practice_verification` request. Queue inspection is available for `lifecycle` and `condense`. |

The owner applies the [active mode](#era-modes) across tasks and clients. See [Owner policies and evidence](#owner-policies-and-evidence) for Bastion’s read and evidence settings.

[Owner stages](src/era/hosts/owner_stage_cli.py) · [Mindset revisions](src/era/experience/mindset.py)

## Integration guide

### Owner installation and network setup

**The local SDK and the HTTPS client connect to an owner that keeps the model configuration, database, journal and policy.**

![Two clients with different permissions connect to one owner over mutually authenticated HTTPS.](assets/02-owner.svg)

Follow [Quick start](#quick-start) once to install the owner. Keep the PostgreSQL settings available in each new shell. The `doctor --offline` command connects to the database without calling a model.

To share the installation, finish the active local session and start the HTTPS owner service. Give each client its own certificate and grant rights by namespace. A read-only client can consult material that a publisher contributed.

Multiple clients can keep tasks open concurrently. The owner processes requests sequentially, so a long model call can delay another request.

Open an existing profile with its original build, database, absolute path and namespace. This kit does not include a migration for older profiles. Switching modes within a compatible installation is separate from upgrading a profile.

[Setup](docs/en/getting-started.md) · [Network](docs/en/network.md)

### Validate a beacon in Python

**A caller can validate the metadata and evaluate predicates locally before integrating the address with a publication workflow.**

```python
from era.experience.beacon import evaluate_condition, validate_metadata

# The beacon_json field of skill S21@2
metadata = validate_metadata({
    "schema": "beacon-v1",
    "address": {"goal": "Count installed frames",
                "relation": "Photos to distinct frame marks",
                "constraints": ["One floor"]},
    "pre": [{"fact": "marks.stable", "op": "eq", "value": True}],
    "post": [{"id": "count_checked", "fact": "count.checked",
              "op": "eq", "value": True}],
    "dependencies": [{"artifact_id": "K05", "version": 1},
                     {"artifact_id": "T09", "version": 1}],
})
condition = metadata["pre"][0]
for facts in ({}, {"marks.stable": False}, {"marks.stable": True}):
    print(evaluate_condition(condition, facts)["state"])
```

The output is `unknown`, `false`, then `true`. The three outcomes distinguish missing information from an observed mismatch and an observed match. For example, an adapter can ask for an observation when the value is missing and choose a different method when it is false.

Use `eq`, `ne`, `in`, `gte`, `lte` or `exists` according to the kind of fact. The validator normalizes labels and checks types. A postcondition requires a unique ID. A dependency names `artifact_id` and `version` and can carry `satisfied_by`. Its fact predicate is evaluated against the current situation.

This example checks the contract structure and one predicate. The owner checks whether K05@1 and T09@1 exist and are eligible. Run the example with the installed interpreter and `python examples/beacon_contract.py`.

[Runnable contract](examples/beacon_contract.py)

### Bind a WorkOrder in Python

The [frame example](#workorder) uses one contract and two sets of photo marks. Run the following with the installed interpreter. It validates both inputs locally and shows why the host still needs a result check.

```python
from era.experience.work_contract import FORMAT
from era.experience.work_order import WorkOrder

fields = {
    "schema": FORMAT,
    "goal": "Count installed frames",
    "relation": "Photos to distinct frame marks",
    "standard": "FRAME_COUNT", "revision": 1, "operator": "manual",
    "input_schema": {
        "type": "object",
        "properties": {
            "floor": {"type": "integer"},
            "marks": {"type": "array", "items": {"type": "string", "minLength": 1}},
        },
        "required": ["floor", "marks"],
    },
    "output_schema": {"type": "integer", "minimum": 0},
    "constraints": [
        "All photos are from one floor.",
        "Each frame has one stable mark, unique on that floor.",
    ],
    "criterion": "Return the number of distinct frames represented in the photos.",
}
order = WorkOrder.from_fields(fields)
first = {"floor": 4, "marks": ["7", "9", "7"]}
second = {"floor": 5, "marks": ["7", "8", "9", "8"]}
assert order.accepts_input(first) and order.accepts_input(second)
assert order.accepts_output(2) and order.accepts_output(3)
for run in (first, second):
    print(run["floor"], len(set(run["marks"])))
```

The output is `4 2` and `5 3`. Both counts fit the output schema, but only 3 is correct for floor 5. The host must also establish that the marks are stable and unique on that floor.

In a trusted owner adapter, call [`NetworkOwner.work_order`](src/era/hosts/network_owner.py) once per task. Use the authenticated peer fingerprint and a fresh task key. The returned function keeps the contract and the input values bound to each request.

```python
def bind_floor(network_owner, fingerprint, session, task, values):
    return network_owner.work_order(
        fingerprint, session=session, task=task, fields=fields, values=values
    )
```

Use that function for `open` with an absolute `deadline`, then `query` and the remaining task actions. When proposing a Bastion procedure, begin its `when` field with `order.anchor` and put the reusable method in `action`. The anchor identifies the specification, so several skills can share it. The owner checks the operator’s availability and the evidence for the result separately.

### Read a fact over the network

For snippets importing `examples.*`, run Python from the source or kit root with the installed interpreter. The examples are distributed alongside the wheel.

**In Bastion, open a task, issue a query, answer an optional factual clarification and relay the selected advisory with its evidence label.**

```python
import json
import os

from examples.recall import recall

def recall_with_log(profile, question, path, ask=input):
    with open(path, "x", encoding="utf-8") as log:
        def save(body):
            log.write(json.dumps(body) + "\n")
            log.flush()
            os.fsync(log.fileno())
        return recall(profile, question, ask, save=save)
```

Use a client profile for the owner. Enable factual advice in a new owner profile with `recall_advice=True` in `era.hosts.standalone_session.initialize`. The default is false. Run `python examples/recall.py CLIENT_PROFILE "QUESTION"` with the installed interpreter. A selected fact prints with its evidence grade. Otherwise the command shows the owner’s reply, including any availability or evidence reason.

The helper makes one query, handles one factual question in `clarification` and closes the task. Supply one line of up to 240 characters for that answer. A client that needs encoding recovery must use `retry_encoding` on the open task before closing it.

For a task interpretation interview, handle `state="clarification_required"` and `phase="read"` before closing the task. Send `answer_clarification` with the latest `clarification_id` and the worker’s `answer`. A worker can answer `unknown` or explicitly `decline`. Keep the same session and task throughout. The short factual example above handles only the separate factual follow-up.

For recovery across interruptions, pass a fresh log path to `recall_with_log`. It saves each request before sending. If a request raises, inspect the error and its saved body. To recover a missing acknowledgment, replay the identical body with the same client profile while the task is valid. An `open` replay keeps the original session, task, text and absolute deadline.

[Network client example](examples/recall.py)

### Publication receipts and cross-session delivery

**This Bastion example uses the SDK to record the worker’s report, request publication and identify the versions admitted by the owner.**

```python
def publish_method(owner, task_key, journal, result, lesson):
    report = owner.submit_report(
        task_key, outcome="success", publish=True,
        journal=journal, result=result,
        experience_candidates=[lesson])
    if report.get("state") == "clarification_required":
        return report, set()
    receipt = report["publication_receipt"]
    versions = {(v["id"], v["version"])
                for v in receipt["accepted_versions"]}
    return receipt, versions

def matching_versions(reply, accepted):
    if reply.get("state") in {"clarification_required", "declined", "cancelled"}:
        return None
    delivered = {(v["id"], v["version"])
                 for v in reply["artifacts"]}
    return accepted & delivered
```

Query each task before reporting. If the read returns `clarification_required` with `phase="read"`, answer with `owner.answer_clarification` on the same task and inspect the resulting reply. Stop on `declined` or `cancelled`. If publication needs clarification, complete the [contributor interview](#continue-a-contributor-interview) before reading the receipt.

In the second session pass the final query reply to `matching_versions`. Here `None` means that the read has no final delivery to compare. An empty set means that no accepted version appeared in `artifacts`. A match establishes delivery. Check the outcome of applying the method separately.

| Receipt field | What the caller can establish |
| --- | --- |
| `report_recorded` | The task report is in the journal. |
| `publication_requested` | The worker asked the owner to assess the contribution. |
| `accepted_versions` | The owner admitted these IDs and versions. |

With collection enabled, the SDK treats a bare text candidate as a proposed action. Be prepared to supply the remaining observations from the journal in a structured reply.

For Solo and Anarchy, inspect the network report’s `admitted` entries and a later query’s `advisories`. Match the ID and version for exact delivery. Use the lineage to trace a later copy or addition. Track admission, delivery and verified use separately.

[Run the two-session example](docs/en/getting-started.md#two-sessions) · [SDK source](examples/shared_experience.py) · [Frame-counting example](examples/tower.py)

### Continue a contributor interview

**In Bastion, a network client can turn a pending FA question into a revised report while retaining its task, outcome and operation identity.**

On `open`, save `experience_request["context_id"]`. Query the task, then save and send the first `report` with its session, task, stable operation ID, outcome, journal and result. Put the context ID and candidate items in `positive_experience`. The open task lists proposal types such as `procedure` and `fact` in `experience_request["types"]`. Each item supplies its type, `status="observed_success"`, goal, when, action, result, check, limits and a verbatim journal excerpt of 4 to 512 characters as evidence. The owner classifies admitted material into one of the three stored artifact types.

```python
from examples.contributor import prepare_revision

def send_revision(client, draft, pending, items, observation, save):
    revised = prepare_revision(draft, pending, items, observation)
    save(revised)
    return revised, client.request(revised)
```

Pass the latest draft and owner reply. Read `instructions`, `questions` and any `unresolved` fields. Supply the complete revised item list and append new observations to the journal. A factual result is one statement.

Use `save` to persist the revised request before dispatch. If the reply is lost, check its operation receipt with the same publisher profile. On `operation_not_found`, resend that saved request unchanged. A new `clarification_required` response supplies the next clarification ID.

When the author has no new evidence, keep the structured Bastion report unchanged and add the latest `clarification_id` and `clarification_answer="unknown"` at report level. If the original used `experience_candidates=[text]`, first replace that field with `positive_experience={"context_id": pending["context_id"], "items": [{"action": text}]}`. Keep the same outcome, result and journal. The FA then decides from the existing record. To withdraw all proposed items, send an empty `items` list.

**Solo** keeps the original report unchanged. Add only the latest `clarification_id` and `clarification_answer` at report level. For a read question, send `answer_clarification` with `clarification_id` and `answer` on the same task. Use `unknown` when the worker cannot add information or `decline` to cancel the interview. **Anarchy** skips both interviews.

#### Inspect the outcome

For a final network publication decision, inspect the returned `admitted` versions. The local SDK exposes its admitted versions in `publication_receipt["accepted_versions"]`. An empty set leaves the proposed handoff unconfirmed.

[Interview helper](examples/contributor.py)

### Connect clients on different machines

**An owner host exposes its HTTPS listener. Each client stores a profile and its own private key on the machine that runs the client.**

#### Owner host

Choose a reachable bind address and a DNS name the clients resolve. Configure the listener with the owner profile, the current grant file, the client CA and the owner’s server certificate and key. The server certificate’s subject alternative name must cover the DNS name or IP used by the clients.

```sh
python -m era.hosts.network serve \
  --config /data/era/owner-session.json --grants /data/era/grants.json \
  --ca /certs/client-ca.crt --cert /certs/server.crt \
  --key /certs/server.key --host 192.0.2.10 --port 8443
```

The address and paths are examples. The listener defaults to loopback. On a shared installation, finish the active local session before starting the service.

#### Client machine

The endpoint is an HTTPS origin. Relative certificate paths resolve from the client profile’s directory. A second machine uses the same endpoint and namespace with its own certificate and key.

```json
{"endpoint": "https://era.example.org:8443", "namespace": "team",
 "ca": "server-ca.crt", "cert": "client-a.crt", "key": "client-a.key"}
```

On the owner, use the lowercase SHA-256 fingerprint of each client’s DER certificate as the grant key. The names below are placeholders for those fingerprints.

```json
{"clients": {
  "<fingerprint-a>": {"client": "station-a", "agent": "writer",
                      "namespace": "team", "permissions": ["read", "publish"]},
  "<fingerprint-b>": {"client": "station-b", "agent": "reader",
                      "namespace": "team", "permissions": ["read"]}
}}
```

[Network setup](docs/en/network.md)

### Network operations and recovery

**A session and task identify the work. A publication receipt also depends on the mode, namespace, client, agent and operation ID.**

All modes use `read` for `open`, `query` and `close`, `publish` for `report` and `receipt`, and `revoke` for `revoke`. Solo also accepts `answer_clarification` with `read`. Anarchy skips interviews. Bastion supports the full set below.

| Grant | Permitted network actions |
| --- | --- |
| `read` | `open`, `query`, `retry_encoding`, `answer_clarification`, `close` |
| `guidance` with `read` | `query` with `guidance=True` and `clarify_address` for a choice of addresses. Answering a guided question requires the same certificate to retain `guidance`. |
| `publish` | `report`, `receipt`, `observation`. The observation path also checks the signed event. |
| `revoke` | `revoke`. An administrator can withdraw a specific artifact and give a reason. |

#### Confirm a transfer across machines

A opens a task, queries the owner, completes its work and reports. Save the original requests, absolute deadline, mode, operation ID and final `admitted` pairs. B opens a distinct task and queries from another machine. [Compare delivered versions](#a-network-of-clients-and-one-owner) after resolving any questions. For factual recall, preserve the selected advisory, evidence label and scope.

#### Recover an interrupted report

```python
from era.hosts.network import NetworkClient

def recover_report(profile, original):
    client = NetworkClient(profile)
    return client.request({"action": "receipt",
                           "operation": original["operation"]})
```

Recover in the mode that accepted the report, using the original namespace and publisher identity. A missing receipt in a different mode tells you nothing about the original operation.

| Original mode | Missing receipt | Changed request |
| --- | --- | --- |
| Bastion | `operation_not_found` | After reservation, a competing operation or changed normalized payload can cause `operation_conflict`. |
| Solo or Anarchy | `unknown_operation` | Reusing an operation ID with different content can cause `operation_payload_changed`. |

After confirming the original scope, resend the latest saved request unchanged if the receipt is missing and the task is still valid. For Bastion’s `unresolved` state, inspect the owner journal. A [pending interview](#continue-a-contributor-interview) has its own rules for revisions.

When rotating a certificate, keep the same client and agent names in the replacement grant to keep its receipt scope. A revoked revision can invalidate an old borrow. The original receipt still records the historical admission. Save each delivery. If a later HTTPS refresh removes a revision from the current slice, the owner can reject its application report even though the earlier delivery remains on record.

[Operations](src/era/hosts/network_owner.py)

### Read a worker’s activity from the owner

**For a Bastion task, inspect the native worker passport and successful application history in an initialized, authorized owner process.** Solo and Anarchy use task identifiers such as `fa-agent-…`, which have no native passport or verified practice history.

```python
from era.experience import fa, weights
from era.storage import database as db

def agent_activity(worker_id):
    passport = fa.passport_view(worker_id)
    if passport is None:
        return None
    health = passport["routing_health"]
    used = db.memory_rows().verified_history(worker_id)
    return {
        "worker_id": worker_id,
        "generation": passport["generation"],
        "availability": passport["availability"],
        "counted_outcomes": health["sample_n"],
        "verified_successes": health["verified_success_n"],
        "success_rate": health["success_rate"],
        "distinct_successful_cards": len(used),
    }

def contribution_score(author_id, topic):
    return weights.author_score(author_id, topic)
```

In `examples/activity.py`, the card count measures distinct material IDs with a successful verified application and learning permission. If the success rate is `None`, there are no counted outcomes yet. A worker’s counted outcomes and an author’s topic score use different populations. Use the author attached to the contribution when requesting `contribution_score`.

For usage accounting, `metrics.llm_usage(task_id=...)` or `metrics.llm_usage(borrow_id=...)` reports the recorded model calls in that scope. To attribute costs to a worker, first identify its tasks or borrows on the owner. Preserve unknown cost as unknown and avoid counting overlapping scopes twice.

[Activity example](examples/activity.py) · [Call accounting](src/era/experience/metrics.py)
