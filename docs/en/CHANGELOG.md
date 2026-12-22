# Era 0.1.1

Day-one patch for 0.1. Use a fresh database and new directories for a separate installation. Keep existing profiles on their original build. This patch does not migrate data.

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
