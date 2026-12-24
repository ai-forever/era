# Era 0.1.2.1

- Solo and Anarchy require the original WorkOrder to close a bound task. Replaying an accepted Solo report with the same clarification answer returns its receipt even after the deadline.
- Bastion binds a task to the WorkOrder and its input at opening. Continue the same task with the original handle or an equivalent one. Open a new task for a new input.
- Solo and Anarchy retain `done_criteria` in the task and in newly recorded sources. The FA sees the criterion during writing, reading and clarification.
- A structured `positive_experience` report must include the current opening's `context_id`. Solo and Anarchy return HTTP 409 for a missing or mismatched ID. A corrected report can reuse the same operation. The simple `experience_candidates` form remains available.
- Indentation around an explicit correction no longer puts the supporting passage outside its quote. The previous value is still rejected.
- Solo and Anarchy compare relevant results across pages before spending the delivery budget. This can require extra FA calls. They also filter incompatible WorkOrder addresses before classifying copies and additions.

For an earlier installation, keep the old build and data together and set up a separate profile. No historical records are rewritten.

# Era 0.1.2

## Release candidate for Windows x64

- Owners can switch between [Bastion, Solo and Anarchy](../../README.md#era-modes) between tasks. All modes share one beacon graph and preserve revision origins.
- In Bastion the FA reviews disagreements with the verifier and can select an eligible interpretation, ask for context or decline. In Solo the FA can question readers and contributors and decides independently.
- An `unknown` answer ends questioning and lets the FA decide on the available information. Task interpretation and contributor interviews allow two rounds each. Bastion’s separate factual recall allows one follow-up.
- In all three modes, [WorkOrder](../../README.md#workorder) keeps the task requirements separate from each run’s input. Era can look up a procedure by the same beacon address when the input changes.
- Document sections use the same vote checks as individual cards. If concurrent changes repeatedly invalidate a publication, Era stops after three attempts and rolls back the incomplete group.

- HTTPS workers retain model providers registered by the owner when the server starts. Each request gets an independent provider context.
- Invalid text fields in legacy WorkOrders now produce a validation error before a model call.
- Solo and Anarchy now check the original WorkOrder and its input when a task resumes, including after an owner restart. Use a new task for new input.
- Network reports in Solo and Anarchy require a valid `outcome` and nonblank `journal` and `result`. Invalid reports leave the task open so the client can correct them and reuse the operation ID.

# Era 0.1.1

## Installation and diagnostics

- Added [`install.py --json`](getting-started.md#scripted-installation). An installation writes one JSON result to stdout. Cleanup warnings stay on stderr.
- Added an optional `doctor --offline --check-mcp` probe. It imports FastMCP in an isolated interpreter and reports `INCOMPLETE` if the import fails. The default doctor skips this probe.
- The installer explains how to obtain or build the kit if the manifest is missing. It reports invalid destinations, blank namespaces and invalid token limits before creating the virtual environment.
- Fixed forwarding of namespace and model values starting with a dash. Explicitly empty values are preserved for validation. Blank proxy options and verifier effort are rejected early.
- Failed setup commands and child process output are withheld from error messages. Invalid argument values are hidden. Use `--proxy-env` to keep credentials out of command history.

## Building and testing

- Fixed clean Linux and macOS builds missing the portable `tzdata` wheel. The download plan follows the locked inventory. Windows-only `pywin32` stays on Windows.
- The [builder and platform tests](release.md) now default to `../era-builds/dist` instead of `dist`. Set `ERA_BUILD_DIR` for both or pass `--out` to the builder. The release checklist uses separate caches per target.
- Added type annotations to `read_version` to fix the mypy failure. Added regression tests for installer arguments, output, error handling, MCP, dependency selection and partial caches. The unsupported-platform test now uses a temporary manifest.
- The installation test checks JSON output and the MCP import. A release test checks that the README, both changelogs and installation paths match the package version. Updated the [contributor checks](../../CONTRIBUTING.md).

## Documentation and examples

- [Quick start](../../README.md#quick-start) separates source builds from offline installation, with checksums, PostgreSQL setup, Codex login and commands for Windows and POSIX shells. Updated the Russian installation and development guides.
- Replaced the inline two-session example with a [runnable SDK demo](../../examples/shared_experience.py) and tests. It checks revision identity and reuses a pagination header on a second endpoint. A request for clarification stops the example before it reads a publication receipt.

# Era 0.1

Initial release of Era for sharing knowledge, skills and tool contracts between AI agents.
