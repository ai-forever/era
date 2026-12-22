# Contributing to Era

Use a clean source checkout and an activated, separate **CPython 3.12** environment. Keep the environment and test data outside the checkout. The offline installation ZIP omits `tools/release/`. Use the source checkout for development checks.

## 1. Quick local checks

```sh
python -m pip install -r requirements/dev.txt -e .
python tools/check_quality.py
python -m pytest -q tests/test_release_guard.py tests/test_beta_release.py tests/test_installer_options.py tests/test_shared_experience.py
```

The quick run needs no database or model. The two-session integration case skips until the full run below enables isolated storage tests. The quality command runs Ruff, import-linter, and mypy for the entire package on Linux and Windows targets. Apply `python -m ruff format` before submitting changes. Preserve the layer contracts in `pyproject.toml` and add tests for new behavior. New modules under `src/era` are included automatically. Run `python tools/check_all_types.py` to check both targets.

## 2. Full integration from source

Install PostgreSQL 16 server and client tools, including `initdb`, `pg_ctl`, `pg_dump` and `pg_restore`. Use a regular account with permission to start a local loopback server and a writable temporary directory. The wrapper starts an isolated cluster and stops it after the command. No external model or existing profile is needed.

```sh
python tools/release/with_postgres.py python tools/release/check_candidate.py integration
```

This command enables the concurrent receipt exercise inside the disposable cluster. A plain pytest run can skip database tests.

## 3. Offline kit

From the checkout use `python tools/release/with_postgres.py python tools/release/e2e.py /absolute/path/to/era-VERSION.zip`, substituting the downloaded ZIP path. For manual installation from a ZIP, follow [getting started](docs/en/getting-started.md) from its unpacked root. See the [release checklist](docs/en/release.md) for what is verified.

## Test file naming

Name test modules after the behavior they cover, for example `test_channel_upgrade.py`.
Keep release identifiers in the fixtures or test cases that need them.

`tests/compat_v2/` contains a frozen reference implementation of the single-reader
fact format. Compatibility tests import it directly. Pytest skips it during collection.

## Submit changes

Use a focused branch, explain the behavior change and include test results in your pull request. Open a public issue for ordinary defects. Report security issues through [the private channel](SECURITY.md).

## Release notes

For user-visible changes update both the [English changelog](docs/en/CHANGELOG.md) and the [Russian changelog](docs/ru/CHANGELOG.md). Use the same version heading in both. The release owner sets the version in `src/era/_version.py` and tags the reviewed commit with `v` followed by that exact version. Development, preview and local builds are published as prereleases.
