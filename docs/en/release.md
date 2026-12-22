# Release checklist

## Source and approval

Use a clean checkout, a separate CPython 3.12 environment and PostgreSQL 16 binaries. The release ZIP is for offline installation. It contains runtime sources and tests, but omits `tools/release/`. Run commands on this page from the checkout. See [Contributing](../../CONTRIBUTING.md) for fast and full tests.

Before creating a tag, the release owner reviews the tracked files, confirms publication rights for the source, dependencies and notices, and records the support owner. Check `LICENSE`, `THIRD_PARTY_NOTICES.md`, `SECURITY.md`, the experimental platform list and any remaining limitations. Reject personal profiles, saved memory, logs, credentials, private paths or unapproved data anywhere, including fixtures, source history and release notes. The file inventory alone cannot establish consent or prove absence of private data. Require reviewed changes and protect release tags in the hosting repository. Verify the [private reporting form](../../SECURITY.md) from an ordinary contributor account.

## Rehearse locally

```sh
python -m pip install -r requirements/dev.txt .
python tools/release/sources.py
python tools/check_quality.py
python tools/release/build.py --out ../era-builds/dist --cache ../era-builds/cache/universal
python tools/release/compare.py ../era-builds/dist/era-VERSION
for platform in windows-x64 linux-x86_64 macos-arm64; do
  python tools/release/build.py --out ../era-builds/dist --cache "../era-builds/cache/$platform" --platform "$platform"
done
python -m pytest -q tools/release/platform_checks.py
python tools/release/build.py --out ../era-builds/dist/warm --cache ../era-builds/cache/universal
python tools/release/check_candidate.py lint ../era-builds/dist/era-VERSION.zip
python tools/release/with_postgres.py python tools/release/check_candidate.py integration ../era-builds/dist/era-VERSION.zip
python tools/release/with_postgres.py python tools/release/e2e.py ../era-builds/dist/era-VERSION.zip
```

Replace VERSION with the value reported by `python -c "from era_bundle.version import VERSION; print(VERSION)"`. Start with empty output directories and a separate empty cache for each target. The build and platform tests default to `../era-builds/dist` relative to the checkout. If you pass a custom `--out`, set `ERA_BUILD_DIR` to the same absolute path for the platform tests. The explicit `--out` takes precedence over this variable. The first download needs network access. The second build reuses verified dependencies. Keep both SHA-256 values with the commit ID and tool versions. On the same toolchain require byte-identical ZIPs. On different toolchains compare the manifest, dependency hashes, wheel modules and package metadata. Compare the second tree as well if a toolchain differs. The main build verifies `BUNDLE_CONTENTS.json` and the locked wheels. The comparison checks the mapping in `tools/release/layout.py`, installed modules, Python range, dependency metadata and platform coverage.

Use a separate temporary directory for each negative test. Change a file, remove one and try an unsupported host in separate copies. Check that the installer refuses each before using the profile. Restore a verified ZIP and repeat using the agreed empty destinations. Record the OS, processor architecture, PG version, checksum, doctor result and SDK receipt after process restart. A check on one platform does not qualify others. ML Space also needs an environment restart on persistent storage and a successful recovery from a cold backup. Treat targets lacking these records as experimental.

### Platform-only archive

Without `--platform` the bundle is universal: `dependencies/` holds the wheels of all three platforms and one ZIP installs everywhere. `--platform` picks a single route of `wheelhouse.ROUTES` — `windows-x64`, `macos-arm64` or `linux-x86_64` — and ships only its wheels, which makes the archive smaller:

The result is `../era-builds/dist/era-<version>-<platform>/` and `../era-builds/dist/era-<version>-<platform>.zip` (for example `../era-builds/dist/era-<version>-windows-x64.zip`); the manifest records the platform, and `compare.py` checks that only this platform's pins are covered. The installer needs no flag: it still verifies `BUNDLE_CONTENTS.json` and `pip` installs from the single platform's wheelhouse. A platform build can be installed only on that platform.

A new top-level file or folder must be added to `tools/release/layout.py`; the build stops until it is either shipped or deliberately excluded.

## Prepare a source checkout

Use `python tools/release/sources.py --export ../era-builds/dist/era-source-VERSION.zip` to export the checkout without Git history, caches, virtual environments or dependencies. Keep this archive separate from the offline kit. Its root includes `tools/release/` (the one directory the offline kit itself omits). Extract it into an empty folder and repeat the build there. In a dedicated Git checkout run `python tools/release/sources.py --tracked` to match all tracked paths to the source inventory. The source check also rejects unexpected file types, links and common patterns of private data. Review the content and its licensing separately.

The two candidate checks extract independent copies of the same ZIP, verify the manifest, and use the extracted modules and tests. The integration step runs with the concurrent receipt test enabled. Missing that exercise or skipping any test blocks the release. Preserve the final JSON summaries with the archive checksum. The local installation exercise uses offline responses.

## Publication

Review the archive and installation reports before tagging the release. Publish the verified archive manually.
