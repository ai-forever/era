# Getting started with Era Standalone

Era gives agents access to experience that an owner has admitted into a shared memory. A new installation starts empty. The owner selects models, decides which clients may connect and controls publication.

## Prepare PostgreSQL

For a new local installation, open psql as a database administrator. Use unused names and set the password at the prompt.

```sql
CREATE ROLE era_owner LOGIN;
\password era_owner
CREATE DATABASE era_local OWNER era_owner;
```

Set `ERA_PG_HOST=127.0.0.1`, `ERA_PG_USER=era_owner` and `ERA_PG_DBNAME=era_local` in the owner environment. In PowerShell use `$env:ERA_PG_HOST = "127.0.0.1"` and repeat for the other variables. In Bash use `export ERA_PG_HOST=127.0.0.1` and repeat. Supply `ERA_PG_PASSWORD` through your secret manager. Keep these variables available for installation, diagnostics and later sessions. The defaults are port 5432 and `ERA_PG_SSLMODE=require`. For a local-only test database without TLS on loopback, set `ERA_PG_SSLMODE=disable` in that shell only.

## Build from source

Start at the source root containing `tools/release/build.py` with network access and a new output directory. In PowerShell run `py -3.12 -m venv ..\era-build`, then `..\era-build\Scripts\Activate.ps1`. On Linux or macOS run `python3.12 -m venv ../era-build`, then `. ../era-build/bin/activate`.

```sh
python -m pip install -r requirements/dev.txt .
python tools/release/build.py --out ../era-builds/dist --cache ../era-builds/cache/universal
python tools/release/compare.py ../era-builds/dist/era-0.1.1
cd ../era-builds/dist/era-0.1.1
```

Check that the comparison reports no problems. Continue with [Install a new owner](../../README.md#install-a-new-owner) in this directory. If installation fails, address the first error and reuse the paths only if both are absent.

## Install an offline distribution

Prepare PostgreSQL 16 separately. Give the owner a database role allowed to create schemas. Set `ERA_PG_HOST`, `ERA_PG_DBNAME`, `ERA_PG_USER` and `ERA_PG_PASSWORD` in the owner process through a secret manager. The default port is 5432 and the default SSL mode is `require`. The offline check connects to that database. Authorize the Codex CLI for the example below. See [platform requirements and experimental targets](platforms.md).

Unpack the distribution and use Python 3.12. One archive serves Windows x64, macOS on Apple Silicon and Linux x86-64 (including ML Space); it includes the Era wheel and the runtime dependencies for every supported platform. A platform-only archive is built with `--platform` and contains one platform's wheels; see [release](release.md). The following example uses Windows PowerShell. On macOS, Linux or ML Space run the same `install.py` with `python3.12` and POSIX paths; see [platforms](platforms.md) and the Russian [installation guide](../ru/INSTALL.md).

```powershell
py -3.12 -B install.py --venv C:\Era\venv --data-root C:\Era\memory --namespace team --backend codex
C:\Era\venv\Scripts\era-terminal.exe doctor --offline --config C:\Era\memory\owner-session.json
```

Choose two new directories outside the distribution. Supply your own paths in both commands. The offline check verifies the installation. Model-backed work also requires a configured model login or provider. For Codex, install the skill into the desired project using `python -B skills/era/scripts/install_skill.py --project <absolute-project-directory>`. Start a new chat in that project and ask the Era skill to connect it to your installation.

## Scripted installation

Add `--json` to the installation command to receive one JSON object on stdout. The installer suppresses child process output in this mode. Read stderr separately for cleanup warnings. Check the exit code before using the result.

| Exit code | Status | Meaning |
|---|---|---|
| 0 | `installed` | Use `config` and `python` from the result. |
| 2 | `failed` | Check the arguments, host and prerequisites described in `error`. |
| 1 | `failed` | Check the kit or the installation step named in `error`. |

For an authenticated HTTP proxy, use `--proxy-env ERA_PROXY_URL` and supply the value through the environment. A literal proxy URL on the command line can appear in shell history and process listings. Treat the returned local paths as private.

## Use the memory

Ask the connected agent to use Era for its task. The first request on empty memory can return no cards. After the task, the agent can submit its report. The owner’s publication policy determines whether the report also requests admission of new experience. A later agent can retrieve an admitted revision when it applies to the new task.

A service owner can also accept remote clients with individual TLS certificates and namespace grants. The service keeps the database, model access and publication decisions on the owner's machine. The [network guide](network.md) covers setup, rights, revocation and retries. The [publication guide](../../skills/era/references/publication.en.md) explains the receipt fields returned to a client.

[SDK, model setup and operation recovery](standalone.md)

## Existing owner

Reopen a profile with its original build, database, path, namespace and configuration. Automatic opening never upgrades it. Never point `install.py` at existing data.

## Two sessions

A developer fixes a pagination bug on one Forge API endpoint. A second SDK session encounters the same problem on another endpoint. Both use the same Era owner and project. The script compares revision identifiers across sessions. The second client reads the header name from the delivered card. It never executes card text.

**Use a disposable owner with PostgreSQL and configured models.** This example can incur model charges and publish to the profile. Python runs both client tasks against synthetic pages without contacting a Forge server. The configured owner handles publication and retrieval.

Run [shared_experience.py](../../examples/shared_experience.py) from the unpacked kit after setting up model access.

```powershell
& "$HOME\era-env\Scripts\python.exe" -I -B examples/shared_experience.py --config "$HOME\era-data\owner-session.json"
```

```sh
"$HOME/era-env/bin/python" -I -B examples/shared_experience.py --config "$HOME/era-data/owner-session.json"
```

| Session | Stopping at the first short page | Following the continuation header |
|---|---|---|
| 1 · Issues | 11, 12 | 11, 12, 13 |
| 2 · Reviews | 21 | 21, 22, 23, across an empty middle page |

Compare the ID and version printed under `Accepted revisions` and `Received revision`. A successful run prints `Verified` and exits with code 0 after checking the ordered review IDs. If the owner requests clarification, declines publication, withholds the revision or returns a card without a recognizable header, the demo stops without claiming success. Running it again starts new sessions. See [SDK operations](standalone.md) for recovery.
