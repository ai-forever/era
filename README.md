# Era 0.1.1

**Collective experience for AI agents**

![A Foundation Agent coordinates the crane operator and the crews guiding a prefabricated frame into position on a tower.](assets/era-cover.png)

Era stores the artifacts of agent work as versioned knowledge, skills and tool contracts. A contributor submits an artifact to an owner. The Foundation Agent (FA) reviews its meaning and applicability. A worker can retrieve the accepted revision in a later session or on another machine. One worker can borrow an artifact and later contribute a new one. The Foundation Agent reviews the exchange on behalf of the owner.

## Quick start

**Day-one patch 0.1.1** improves installation, dependency packaging and diagnostics. [See all changes since 0.1](docs/en/CHANGELOG.md).

**Already running 0.1?** Keep its original build, database and profile together. The installer creates a new owner and does not migrate existing profiles. Try 0.1.1 with a separate database and new directories.

[Русская инструкция](docs/ru/INSTALL.md) · [Changelog](docs/en/CHANGELOG.md) · [Platform requirements](docs/en/platforms.md) · [Existing owner](docs/en/getting-started.md#existing-owner)

Use 64-bit CPython 3.12 with venv and ensurepip on Windows x64, Linux x86-64 (glibc 2.34+) or Apple Silicon (macOS 11+, native arm64). Treat targets without native verification as experimental. [Prepare PostgreSQL 16](docs/en/getting-started.md#prepare-postgresql) and install the Codex CLI for this example. No model call is needed for the checks below.

### Get the kit

- **Release ZIP** — If [Releases](https://github.com/ai-forever/era/releases) lists `era-0.1.1.zip`, compare `Get-FileHash .\era-0.1.1.zip -Algorithm SHA256` (PowerShell) or `shasum -a 256 era-0.1.1.zip` (macOS) or `sha256sum era-0.1.1.zip` (Linux) with the published checksum. Extract it into an empty directory and open that directory.
- **Git or Code → Download ZIP** — These contain source files. [Build from source](docs/en/getting-started.md#build-from-source) first. Run the build commands in the source tree. The offline kit omits `tools/release/`.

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

**Linux or macOS**

```sh
python3.12 -B install.py --check
python3.12 -B install.py --venv "$HOME/era-env" --data-root "$HOME/era-data" --namespace team --backend codex
era="$HOME/era-env/bin/era-terminal"
config="$HOME/era-data/owner-session.json"
"$era" doctor --offline --check-mcp --config "$config"
"$HOME/era-env/bin/python" -B examples/beacon_contract.py
```

Look for `OFFLINE_VALIDATED` and `"mcp_import_ready": true`. The optional `--check-mcp` tests the FastMCP import. The local example prints `unknown`, `false`, then `true`. These checks do not verify model access.

For automation, add [`--json`](docs/en/getting-started.md#scripted-installation) to the installation command.

### Connect Codex

Before the first model call, run `& $era login --config $config` in PowerShell or `"$era" login --config "$config"` in the same POSIX shell. To reuse your current Codex login for the FA only, pass `--codex-use-existing-login` during installation instead. Then [connect your project](docs/en/getting-started.md#install-an-offline-distribution) or try [sharing experience across two sessions](docs/en/getting-started.md#two-sessions).

### Try a bug fix across two sessions

An API client stops at a short page and misses an issue. Session 1 proposes a cursor-based fix. Can a fresh session recover the same revision and use its header to import reviews across an empty page?

The [SDK demo](examples/shared_experience.py) writes to a disposable owner and can incur model charges. [Run the example and interpret the result](docs/en/getting-started.md#two-sessions). Python handles the sample data locally.

## Storage, retrieval and use

An artifact card holds the content and its provenance. A card can also carry a beacon contract that specifies its functional address, prerequisites, expected results and dependencies. At read time, Era resolves the task against eligible revisions and assembles the material the worker can use. For a factual question it can return a qualified statement drawn from a card.

Delivery identifies the revision the worker received. A subsequent application report records what the worker used and the outcome. Verified applications can influence future ranking, contributor reputation and revision decisions.

## Deployment

A native owner serves one namespace. An organization can compose distinct owners into a hierarchy in which a domain FA governs its own workers and acts as a worker for a supervisory FA. That design uses the existing client protocol plus an organizational adapter for delegation, provenance and lifecycle management.

[MIT license](LICENSE)

[Architecture](#architecture) · [Beacon graph](#beacon-memory-as-a-graph) · [FA hierarchy](#organizational-hierarchy-of-foundation-agents) · [Network](#a-network-of-clients-and-one-owner) · [Integration guide](#integration-guide)

## Architecture

### Experience as an artifact model

**In Era, experience is the collection of reusable artifacts produced or curated through agent work. The three artifact types describe how an agent uses the stored material.**

| Artifact type | Content and consumer | Illustrative artifact |
| --- | --- | --- |
| Knowledge | A fact, rule or constraint that an agent reads. | The identifier printed on a frame is unique within one floor. |
| Skill | A procedure a model follows, including its inputs, limits and result check. | Group observations by floor and frame identifier, then reconcile the count. |
| Tool | A call contract for a registered runtime tool. | The floor-filter interface, its required arguments and its response structure. |

#### How supporting records relate to the artifact

Task journals, source passages and host observations supply provenance or evidence. The admission decision identifies which version entered memory. A borrow identifies what was delivered. Application reports describe use and verification. These records support the stored artifact and its lifecycle.

A successful task can produce several artifacts of different kinds. A useful verified step in an incomplete task can also justify a narrower contribution. For a tool artifact, the active harness must permit the tool and the runtime must have its implementation before invocation.

### Roles, identity and authority

**Borrower and contributor are two roles the same worker can take at different stages, even within one task. The Foundation Agent has a separate role on the owner’s side of that exchange.**

![The worker panel groups borrower and contributor as roles of the same agent. A separate panel shows the Foundation Agent responsible for owner-side review.](assets/roles.svg)

| Role | Responsibility |
| --- | --- |
| Borrower | Retrieves an eligible revision for a task. Reports its actual use and observed outcome. |
| Contributor | Submits a candidate artifact, its task context and evidence. Answers questions about missing conditions or contradictory observations. |
| Foundation Agent | Interprets the task and the proposed material. Requests clarification or records a semantic decision under its owner’s policy. |
| Owner | Controls the namespace, model configuration, client grants, journal and publication process. Persists admission and delivery records. |
| Judge | Supplies an independent vote when the admission path requires a panel. A judge’s vote and the owner’s final receipt have different scopes. |

An agent acts as a borrower when it retrieves a revision. Reporting how that revision worked records its use. If the agent also submits a new artifact for admission, it acts as a contributor. The original revision retains its author. In a worker frame, `fa_agent_id` identifies the assigned worker’s passport.

In a hierarchy, the role is relative to the owner. A domain FA reviews work in its own namespace. When its adapter submits an artifact to a supervisory owner, the domain acts as a contributor in a new exchange. The supervisory FA reviews that submission.

### Artifact lifecycle

**The owner maintains separate records for task interpretation, publication, delivery and verified application.**

![Read and write clarification loops connect worker tasks to admission, versioned storage, practice verification and owner-controlled evolution.](assets/era-system.svg)

A query first establishes the task situation. If the functional address or factual scope is ambiguous, the owner can request clarification. A resolved address leads to eligibility checks and a task-scoped response.

A publication request follows a separate path. The FA reviews candidate material and may ask its author for evidence. The owner records any admitted revisions. Later queries can deliver those revisions when their contracts apply. Verification of a subsequent application can update usage evidence, ranking and review eligibility.

### Artifact cards and beacon contracts

**The persistent unit is an artifact revision. Its card contains the content and metadata. Its optional `beacon_json` holds the structured contract used for addressed retrieval.**

![A skill card with ID S21 and version 2 contains its body and provenance, plus an embedded beacon contract with an address, preconditions, postconditions and dependencies.](assets/artifact-beacon.svg)

| Field or structure | Purpose |
| --- | --- |
| `id`, `version`, `kind`, `title`, `body` | Identify a revision and carry the knowledge, skill or tool contract that a worker consumes. |
| `author_id`, `source_task_id`, `class_key`, `env` | Identify the contributor, originating task and classification. Status, validity and retirement constrain availability. |
| `preconditions`, `pre_json` | Store the human-readable applicability description and runtime requirements such as a tool or environment. |
| `beacon_json` | Holds the functional address, typed fact predicates, postcondition IDs and version-pinned dependencies. Optional coverage, claims and observation bindings refine matching and verification. |

Inside the beacon, `address.relation` describes the relationship sought by the task. An inter-artifact relation connects two artifact versions. A superseding revision can carry a new artifact ID and an incremented version. Consumers should compare both values from the receipt.

[Beacon schema](src/era/experience/beacon.py)

### Beacon memory as a graph

**Artifact IDs form nodes in the eligible retrieval graph. Contracts, versioned semantic relationships and observed use supply different kinds of connections.**

![Skill S21 version 2 requires knowledge K05 version 1 and tool contract T09 version 1. Its supersession of skill S17 version 1 is shown as a separate versioned relationship.](assets/beacon-graph.svg)

**Dependencies.** A root card names each required `artifact_id` and `version`. The selector follows dependencies recursively. When `satisfied_by` evaluates to `true` against current facts, the selector can omit that dependency. Otherwise the exact version must be eligible. An incomplete dependency set excludes the root from the delivered bundle.

**Semantic relationships.** An accepted relationship binds source and target IDs and versions, its scope and supporting evidence. Era distinguishes duplication, refinement, exception, supersession, alternative and conflict. Conditions determine which relationships apply to the current situation. A conflict can withhold both revisions.

**Ranking projection.** Era constructs an undirected adjacency over eligible IDs for personalized PageRank. Inputs include eligible dependencies, applicable non-conflict relations and structural links such as co-borrowing. Matched roots and the worker’s eligible verified history seed the calculation. A raw supersession link serves revision management and is excluded from that structural input.

[Dependency selection](src/era/experience/beacon_slice.py) · [Revision relationships](src/era/experience/beacon_relations.py)

### Address resolution and delivery

**The selector resolves a task situation against accepted contract metadata before ranking or composition.**

![Task interpretation leads to address resolution, eligibility checking and dependency-complete composition. An ambiguous address can trigger clarification.](assets/retrieval.svg)

**Interpretation.** The default dual read policy obtains independent readings of the goal, relation and constraints. The host can supply structured facts or bind an observation. In the local SDK, an ambiguous address can return a choice that the caller resolves with `StandaloneSession.clarify_address`. The HTTPS operation `answer_clarification` resumes the separate factual recall interview.

**Contract evaluation.** A missing fact or a nonnumeric observation for a numeric threshold yields `unknown`. Equality on ordinary labels checks both type and value. A prerequisite passes only on `true`. The active harness limits the available tools. Scope, conflicts, validity and permissions also constrain delivery.

**Composition.** The selector considers rank, coverage, dependency closure and the available item and token budgets. A response can contain material that supports only part of the task. For an ordinary artifact reply, the local SDK calculates `ready_to_execute`. On HTTPS, inspect `complete_for_known_graph`, `missing_coverage`, `fallback` and the `execution_plan` when present. The worker must still check the conditions against its task.

For factual delivery, preserve the selected statement and its evidence label. For a procedure, retain the supporting revisions needed to satisfy its contract.

[Selector](src/era/experience/beacon_slice.py)

### Artifact submission and admission

**The contributor proposes experience. The owner checks its evidence and compares the proposal with currently eligible memory, including material outside the contributor’s last query.**

![After intake, an eligible new contribution can be admitted directly. Three judges compare a related change or a submission classified as a repeat. A repeat keeps the original card.](assets/05-admission.svg)

#### The contributor’s clarification loop

The owner can return `clarification_required` with questions about the candidate. The contributor resubmits the full updated items under the same task and operation, appending new observations to the journal. Under strict policy the FA can make a final semantic decision on the available evidence. A positive decision advances the proposal to admission.

#### New, related and repeated submissions

| Submission | Publication route and result |
| --- | --- |
| Independent new experience | An eligible first version with no related material, predecessor or required dependency can enter directly. Its receipt shows `novelty="new"` and `panel_called=false`. |
| A related change | Three judges compare the candidate with existing material. The owner applies its soft or strict vote policy. A revision that passes receives its own admission decision. |
| A repeat in a new report | Three judges compare the proposal. A skipped duplicate returns `reason="existing_experience"` and the existing `artifact_id`. A repeat-only report has `admitted=[]`. |

For short cards, matching text, functional address and environment can mask a change in a typed prerequisite. Check the admitted revision before relying on the changed condition.

Reading an existing card checks its eligibility for the new task. Replaying a publication operation with the same payload returns its saved receipt. Neither operation repeats admission.

[Publication](skills/era/references/publication.en.md) · [Admission classifier](src/era/experience/novelty.py) · [Publication and replay tests](tests/test_publication_novelty.py)

### Factual recall and clarification

**A reader can ask for one fact from a card. Era can ask a follow-up when the missing context would change the answer.**

![The reader provides a task and answers a clarification. The FA checks the evidence before returning attributed advice.](assets/reader-loop.svg)

#### Factual response fields

On the network path, the owner enables factual advice with `recall_advice=True`. It defaults to off. Era can consult this path when ordinary retrieval has returned neither usable artifacts nor advice. A focused question can resolve an ambiguous subject, place or time. The client answers using the original clarification ID.

The review binds the claim to its subject, value, time, polarity and supporting words. Conflicting claims can leave the question unanswered. The response can carry an exact, attributed fact and its qualification. An advisory carries `mode="advice_only"` and `executable=False`.

#### Adapter behavior

Relay the selected advisory body with its dates, attribution and scope. Preserve `fact_evidence` separately. It distinguishes `probable`, `supported` and `confirmed`. An `attributed` result can have either of the first two evidence levels.

One follow-up is available on this factual path. An explicit decline closes the clarification. An unknown answer adds no evidence. Under strict policy the final `fact_decision` is `yes` or `no`. A negative decision carries a `fact_reason`.

[Factual recall](src/era/hosts/fact_recall.py)

### Owner policies and evidence

**Three independent settings govern review effort, the handling of semantic uncertainty and the evidence required for factual delivery.**

![Probable allows attribution, supported requires a verified origin and confirmed requires independent origins.](assets/08-evidence.svg)

| Owner setting | Available behavior |
| --- | --- |
| Read policy | `dual` is the default. `single` is for qualifying, narrow factual questions. `selective` uses dual review when risk or ambiguity requires it. |
| Decision mode | `soft` is the default and can leave an issue unresolved. `strict` allows the FA to make a final semantic decision subject to the owner’s evidence and permission checks. |
| Minimum evidence | `probable` allows delivery of an attributed report. `supported` requires an owner-verified origin. `confirmed` requires corroborating origins, including an attributable one. |

In a network interview about a factual contribution, an automatically routed worker class can be missing from the author context. An explicit, applicable `class_hint` on the open request supplies the topic on this path.

A reader may request stronger evidence. Copies of the same source count as one origin. In the authenticated owner request handler, apply the same policy for each relevant request, including a follow-up. Obtain the fingerprint from the verified TLS peer.

```python
from era.core.decision_policy import decision_mode
from era.core.evidence_policy import minimum_evidence
from era.core.read_policy import read_policy

with decision_mode("strict"), minimum_evidence("supported"):
    with read_policy("dual"):
        response = network_owner.dispatch(peer_fingerprint, request)
```

[Evidence rules](docs/en/evidence.md)

### Verified practice and social reputation

**Borrowing connects an author’s specific revision to another agent’s task. An attributable, verified outcome can change its future ranking.**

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

**Era evaluates candidate worker configurations and candidate environment harnesses through separate controlled comparisons.**

![A worker candidate is tested with the harness fixed. A harness candidate is tested with a fixed reference worker in each active class.](assets/coevolution.svg)

#### Worker generations

The FA assembles a successor worker from current memory for the same task class and environment. Its configuration and referenced artifacts form a new generation linked to its parent. Era compares both workers on the same native held-out tasks under the same harness. Tasks that produced the candidate’s artifacts are excluded. Without independent tasks, deployment cannot proceed.

#### Environment evolution

A harness defines the available tools, limits and interventions for an environment. The FA can propose a subset or a new ordering of its current tools, revised limits or changes to its guidance. One reference worker in each active class uses the old and candidate harnesses on the same working tasks. Each class must have exercises and pass its own checks.

#### Promotion criteria

Paired trials check task-level and aggregate non-regression. A split can require another trial. Changed inputs block deployment. Equal positive performance can pass. Two zero scores give no usable signal for a worker replacement. The unit of change is a versioned worker configuration or harness. The worker passport exposes the model tier and the IDs and versions of the artifacts used to assemble the configuration.

[Worker generation](src/era/experience/fa_generations.py) · [Environment evolution](src/era/experience/envs.py)

### Evolution triggers and evaluation controls

**Task completion supplies practice evidence. Maintenance considers that evidence before it proposes a candidate.**

#### Triggers and controls

When the model budget allows, a maintenance cycle can evaluate a flagged worker or one with enough completed borrows eligible for learning. The default threshold is five such borrows since the worker generation was created. Regular cycles run at least 30 minutes apart and evaluate up to two generations each. Three eligible failures since the current harness was created can trigger a harness review.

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
| Factual recall | A bounded claim and supporting words, with source, date and qualification. | Whether the subject and value match and the evidence meets the owner’s minimum. |
| Step-level transfer | An observed operation, its result and the version of the interface used. | Whether the observation covers the proposed step and the interface still applies. |
| Operational recovery | The procedure and identifiers needed to inspect an earlier operation. | Current state and the original receipt before taking another action. |

#### Sharing across agents

Multiple clients can use an owner’s namespace from different machines. Client grants govern who may read and who may publish. An authorized operator can compare the first client’s proposal and admission receipt with the revisions the second client received.

### A network of clients and one owner

**The network boundary is an owner installation serving one namespace. Remote clients exchange task requests and receipts with that owner.**

![Two machines use separate TLS client identities. Both connect to one owner, where the database, journal and model access reside.](assets/network-hosts.svg)

**Machine A** opens a task with its session key, task key and absolute deadline, then queries the owner. After completing the work, A submits the outcome and any proposed experience under an operation ID. The owner can ask for clarification, run admission and return accepted IDs and versions.

**Machine B** opens its own task, queries the same namespace and gets revisions that qualify for B’s situation. Consequently, A’s publication receipt and B’s delivery can differ. The intersection of their ID/version pairs measures which contributions crossed this boundary. A single client with both read and publish grants can be a borrower and a contributor in the same task.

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
| Clarify | If the parent returns `clarification_required`, the adapter routes the questions to the responsible child. It resubmits the full revised items under the same operation with the latest clarification ID and an append-only journal. |
| Confirm and reconcile | The adapter records the parent’s decision and any admitted ID/version pairs. If a publication reply is lost, it requests `receipt` under the same publisher identity and operation ID. |

Keep an integration ledger keyed by origin owner, namespace, artifact ID, version, content digest and destination owner. It links local provenance to upstream task and publication receipts. Use it to suppress repeated transfers, retain lineage across levels and identify downstream revisions when a source changes. The receiving FA still assesses applicability and evidence. Copies reaching the supervisor through two branches have a common origin.

[Owner grants and receipts](src/era/hosts/network_owner.py)

### Worker activity and verified artifact use

**The owner can reconstruct what a worker borrowed, which revision it applied and how that use was assessed. Those records can also influence the next query.**

![A worker’s task links to a versioned borrow and an application report. Successful verified material can seed its later eligible queries.](assets/agent-history.svg)

| Question | Owner-side evidence |
| --- | --- |
| What did this worker receive? | Link the task’s native agent ID to its borrow record. Inspect the original delivery and `borrows.delivery_history(borrow_id)` for observation-driven delivery refreshes. For a factual follow-up, inspect the final reply’s advisories and factual status. |
| What did it use? | Inspect the application report for the borrow, agent, material version and content hash. The report records a claim. Its verification status distinguishes the claim from verified use. |
| Which experience transfers to its next task? | The owner retrieves distinct artifact IDs with a successful verified application and learning permission for that worker. It intersects that history with eligible material when seeding graph ranking. |
| How did it perform? | The passport reports counted outcomes, verified successes and whether the sample is still being observed. An explicit eligible failure can count before verification. With no counted outcomes, the rate is undefined. |

#### Identity scopes

The network grant identifies a client and agent at the transport boundary. A native worker ID identifies the worker assigned to a task. An author ID credits a contribution. A session, task, borrow and operation each identify a different event or scope. Two client certificates can lead to the same native worker assignment. Use the owner’s recorded task assignment to identify the borrower and attribute its use.

This view covers recorded Era interactions. A worker’s activity elsewhere requires its own observations. Ordinary read clients receive task-scoped replies. The activity view shown later uses authorized owner access.

[Worker passport](src/era/experience/fa_agents.py) · [Eligible history](src/era/storage/core_memory.py)

### Security controls along the task path

**Each boundary answers a different question about identity, access, evidence or authority to act.**

![The host authenticates the peer, authorizes its operation, checks task evidence and records the decision.](assets/security-controls.svg)

| Boundary | Control and observable effect |
| --- | --- |
| Connection | Mutual TLS authenticates the peer certificates. The client verifies the owner’s chain and endpoint name. The owner requires a client certificate and configured trust anchor. |
| Operation | The certificate fingerprint selects the grant. The namespace and operation permission must match. Grant changes take effect on subsequent requests. |
| Task and evidence | The task scope, deadline, accepted revision, current evidence and applicable conditions constrain delivery. A signed host observation is checked against its permitted source and task binding. |
| Execution | The active harness bounds callable tools. Where the host uses an approval gate for an external write or send, the proposed action needs its own valid decision. A factual advisory grants no execution authority. |
| Withdrawal and recovery | The owner journals a publication decision and can revoke a revision. A prior publication receipt describes its historical outcome. A withdrawn borrow can become invalid on replay. |

Protect the owner’s database credentials, administrative grant file and certificate private keys at the host. The owner is the trust boundary for model access and the journal. The HTTPS settings documented here protect the transport between client and owner.

[Network boundary](src/era/hosts/network.py) · [Owner grants](src/era/hosts/network_owner.py) · [Action approvals](src/era/experience/gates.py)

### Soft and strict decision policies

**The owner defaults to `soft`. Strict mode changes how the FA settles semantic uncertainty while preserving the owner’s permission and evidence checks.**

![Soft can retain a minority view. Strict can produce a final FA decision and rejects a single positive panel vote.](assets/decision-modes.svg)

| Decision point | Soft | Strict |
| --- | --- | --- |
| Writer follow-up | Can ask again, reject or leave uncertainty unresolved. | FA can accept or reject each proposal based on the record. An accepted item advances to admission. |
| Explicit unknown | Ends factual read clarification. The report shortcut for an explicit unknown answer is unavailable. | Adds no evidence. The FA can decide from evidence already on record. Explicit refusal ends read clarification. |
| One of three judges votes yes | Keeps a minority version, potentially readable subject to eligibility checks. | Rejects the proposal. Two or three positive votes can admit it in either mode. Zero positive votes reject it in both. |
| Meaning at read time | Unresolved semantic support can produce `needs_evidence`. | Eligible semantic objections or paraphrases can receive final FA review. On the factual path inspect `fact_decision` and, for a negative decision, `fact_reason`. |

A pending question or a transport failure has its own state. The minimum evidence level, scope, polarity, literal support and withdrawal still govern factual delivery. For confirmed facts the resolver checks corroborating lineages, including an attributable origin. Reputation alone cannot promote a claim to confirmed.

The owner selects the mode in its Python execution context. `recall_advice` is a separate initialization option. Choosing strict does not enable factual recall on a network owner by itself.

[Decision mode](src/era/core/decision_policy.py) · [Evidence floor](src/era/core/evidence_policy.py)

### Modules and operating modes

**Choose the component that owns the state or decision you need.**

| Component | Role and entry point |
| --- | --- |
| Local SDK and managed terminal | Use `StandaloneSession` in an adapter or `era-terminal chat` for a managed worker. Both interact with the owner and journal task state. |
| Desktop chat and MCP | Desktop sessions expose task and report workflows. The session-bound MCP interface is query-only and exposes task state, query status and receipts. |
| Network client | `NetworkClient` sends per-task requests to one owner. Its certificate grant selects the available operations. |
| FA and harness | The FA routes or assembles workers. A harness limits tools and supplies environment guidance. Generation and harness evaluations compare proposed changes. |
| Mindset and action gates | The mindset contains FA instructions for general behavior, environments and access. An owner reviews proposed instruction changes. Action gates record decisions on proposed external writes or sends. |
| Polygon and heartbeat | Polygon evaluates proposed workers and harnesses. Heartbeat checks maintenance status and can run eligible work within the model budget. Frozen profiles skip mutations. |
| Owner stages | The owner can run, cancel or check a `lifecycle`, `condense`, `revision` or `practice_verification` request. Queue inspection is available for `lifecycle` and `condense`. |

Read policy (`dual`, `single`, `selective`), decision mode (`soft`, `strict`) and minimum factual evidence (`probable`, `supported`, `confirmed`) answer different questions. They can be selected in the same owner execution context.

[Owner stages](src/era/hosts/owner_stage_cli.py) · [Mindset revisions](src/era/experience/mindset.py)

## Integration guide

### Owner installation and network setup

**The local SDK and the HTTPS client connect to an owner that keeps the model configuration, database, journal and policy.**

![Two clients with different permissions connect to one owner over mutually authenticated HTTPS.](assets/02-owner.svg)

Follow [Quick start](#quick-start) once to install the owner. Keep the PostgreSQL settings available in each new shell. The `doctor --offline` command connects to the database without calling a model.

To share the installation, finish the active local session and start the HTTPS owner service. Give each client its own certificate and grant rights by namespace. A read-only client can consult material that a publisher contributed.

Multiple clients can keep tasks open concurrently. The owner processes requests sequentially, so a long model call can delay another request.

Open an existing profile with its original build, database, absolute path and namespace; opening never upgrades it.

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

### Read a fact over the network

For snippets importing `examples.*`, run Python from the source or kit root with the installed interpreter. The examples are distributed alongside the wheel.

**Open a task, issue a query, answer an optional clarification and relay the selected advisory with its evidence label.**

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

The helper closes a completed read, including one that returned no fact. This example makes one query and can answer one factual clarification. Supply one line of up to 240 characters for that answer. It returns an encoding recovery offer in the reply and ends the read without requesting recovery. A client that needs recovery must use `retry_encoding` on the open task before closing it.

For recovery across interruptions, pass a fresh log path to `recall_with_log`. It saves each request before sending. If a request raises, inspect the error and its saved body. To recover a missing acknowledgment, replay the identical body with the same client profile while the task is valid. An `open` replay keeps the original session, task, text and absolute deadline.

[Network client example](examples/recall.py)

### Publication receipts and cross-session delivery

**The SDK records the worker’s report, requests publication when instructed and identifies the versions admitted by the owner.**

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

def matching_versions(owner, task_key, accepted):
    reply = owner.query(task_key)
    delivered = {(v["id"], v["version"])
                 for v in reply["artifacts"]}
    return accepted & delivered
```

Query the open task before submitting its report. If the owner requests clarification, respond within the same task before accessing its publication receipt. Use `matching_versions` in a second session with an open, relevant task. The intersection answers a precise question about delivery. The consumer must still verify the result of applying the method.

| Receipt field | What the caller can establish |
| --- | --- |
| `report_recorded` | The task report is in the journal. |
| `publication_requested` | The worker asked the owner to assess the contribution. |
| `accepted_versions` | The owner admitted these IDs and versions. |

With collection enabled, the SDK treats a bare text candidate as a proposed action. Be prepared to supply the other required observations from the journal. A structured reply keeps the report-level clarification ID and supplies the full updated `positive_experience` object.

[Pagination fix across two sessions](examples/shared_experience.py) · [Frame-counting example](examples/tower.py)

### Continue a contributor interview

**A network client can turn a pending FA question into a revised report while retaining its task, outcome and operation identity.**

On `open`, save `experience_request["context_id"]`. Query the task, then save and send the first `report` with its session, task, stable operation ID, outcome, journal and result. Put the context ID and candidate items in `positive_experience`. The open task lists proposal types such as `procedure` and `fact` in `experience_request["types"]`. Each item supplies its type, `status="observed_success"`, goal, when, action, result, check, limits and a verbatim journal excerpt of 4 to 512 characters as evidence. The owner classifies admitted material into one of the three stored artifact types.

```python
from examples.contributor import prepare_revision

def send_revision(client, draft, pending, items, observation, save):
    revised = prepare_revision(draft, pending, items, observation)
    save(revised)
    return revised, client.request(revised)
```

Pass the latest draft and owner reply. Read `instructions`, `questions` and any `unresolved` fields. Supply the complete revised item list and append new observations to the journal. Each complete item has `type`, `status`, `goal`, `when`, `action`, `result`, `check`, `limits` and `evidence`. The evidence is a 4–512-character verbatim journal excerpt. A factual result is one statement.

Use `save` to persist the revised request before dispatch. If the reply is lost, check its operation receipt with the same publisher profile. On `operation_not_found`, resend that saved request unchanged. A new `clarification_required` response supplies the next clarification ID.

If there is no new evidence, strict policy also accepts the unchanged pending proposal with its clarification ID and `clarification_answer="unknown"`. Send an empty `items` list to withdraw all items.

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

**A session and task identify the work. An operation ID identifies a particular publication and its receipt.**

| Grant | Permitted network actions |
| --- | --- |
| `read` | `open`, `query`, `retry_encoding`, `answer_clarification`, `close` |
| `publish` | `report`, `receipt`, `observation`. The observation path also checks the signed event. |
| `revoke` | `revoke`. An administrator can withdraw a specific artifact and give a reason. |

#### Confirm a transfer across machines

A opens a task, queries the owner, completes its work and reports. Save the original request bodies, absolute deadline, operation ID and final `admitted` pairs. B opens a distinct task and queries from another machine. Compare B’s returned pairs against A’s admitted pairs. For factual recall, examine the selected advisory and its evidence label. Preserve the scope of any follow-up.

#### Recover an interrupted report

```python
from era.hosts.network import NetworkClient

def recover_report(profile, original):
    client = NetworkClient(profile)
    return client.request({"action": "receipt",
                           "operation": original["operation"]})
```

Use the original publisher identity. If the client raises `RequestError` with `operation_not_found`, resend the latest saved request unchanged. If the returned state is `unresolved`, inspect the owner journal. Interviews allow revisions before reservation. After reservation, a competing operation for the task or a changed normalized payload can cause `operation_conflict`.

When rotating a certificate, keep the same client and agent names in the replacement grant to keep its receipt scope. A revoked revision can invalidate an old borrow. The original receipt still records the historical admission. Save each delivery. If a later HTTPS refresh removes a revision from the current slice, the owner can reject its application report even though the earlier delivery remains on record.

[Operations](src/era/hosts/network_owner.py)

### Read a worker’s activity from the owner

**Inspect the native worker passport and its successful application history in an initialized, authorized owner process.**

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

In `examples/activity.py`, the card count measures distinct material IDs with a successful verified application and learning permission. It does not count views. A worker’s counted outcomes and an author’s topic score use different populations. Use the author attached to the contribution when requesting `contribution_score`.

For usage accounting, `metrics.llm_usage(task_id=...)` or `metrics.llm_usage(borrow_id=...)` reports the recorded model calls in that scope. To attribute costs to a worker, first identify its tasks or borrows on the owner. Preserve unknown cost as unknown and avoid counting overlapping scopes twice.

[Activity example](examples/activity.py) · [Call accounting](src/era/experience/metrics.py)
