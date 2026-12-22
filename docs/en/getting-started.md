# Getting started with Era Standalone

Era gives agents access to experience that an owner has admitted into a shared memory. A new installation starts empty. The owner selects models, decides which clients may connect and controls publication.

## Install an offline distribution

Prepare PostgreSQL 16 separately. Give the owner a database role allowed to create schemas. Set `ERA_PG_HOST`, `ERA_PG_DBNAME`, `ERA_PG_USER` and `ERA_PG_PASSWORD` in the owner process through a secret manager. The default port is 5432 and the default SSL mode is `require`. The offline check connects to that database. Authorize the Codex CLI for the example below. See [platform requirements and experimental targets](platforms.md).

Unpack the distribution and use Python 3.12. One archive serves Windows x64, macOS on Apple Silicon and Linux x86-64 (including ML Space); it includes the Era wheel and the runtime dependencies for every supported platform. A platform-only archive is built with `--platform` and contains one platform's wheels; see [release](release.md). The following example uses Windows PowerShell. On macOS, Linux or ML Space run the same `install.py` with `python3.12` and POSIX paths; see [platforms](platforms.md) and the Russian [installation guide](../ru/INSTALL.md).

```powershell
py -3.12 -B install.py --venv C:\Era\venv --data-root C:\Era\memory --namespace team --backend codex
C:\Era\venv\Scripts\era-terminal.exe doctor --offline --config C:\Era\memory\owner-session.json
```

Choose two new directories outside the distribution. Supply your own paths in both commands. The offline check verifies the installation. Model-backed work also requires a configured model login or provider. For Codex, install the skill into the desired project using `skills/era/scripts/install_skill.py --project <absolute-project-directory>`. Start a new chat in that project and ask the Era skill to connect it to your installation.

## Use the memory

Ask the connected agent to use Era for its task. The first request on empty memory can return no cards. After the task, the agent can submit its report. The owner’s publication policy determines whether the report also requests admission of new experience. A later agent can retrieve an admitted revision when it applies to the new task.

A service owner can also accept remote clients with individual TLS certificates and namespace grants. The service keeps the database, model access and publication decisions on the owner's machine. The [network guide](network.md) covers setup, rights, revocation and retries. The [publication guide](../../skills/era/references/publication.en.md) explains the receipt fields returned to a client.

[SDK, model setup and operation recovery](standalone.md)

## Existing owner

Reopen a profile with its original build, database, path, namespace and configuration. Automatic opening never upgrades it. Never point `install.py` at existing data.

## Two sessions

Use a fresh profile with configured models. Model calls may incur charges. Save the example outside the ZIP as `first.py`. From your project run `python -I -B first.py /absolute/path/to/owner-session.json` with the installed interpreter. An ordinary chat's `finish` records a report only. Here the first SDK session explicitly requests publication and the second checks whether the identical revision is delivered.

```python
import sys
import time
import uuid
from pathlib import Path
from era.hosts.standalone_session import StandaloneSession

accepted = set()
for first, items in [(True, ["A1", "A1", "B2"]), (False, ["C3", "D4", "C3"])]:
    with StandaloneSession(sys.argv[1]) as owner:
        owner.start(uuid.uuid4().hex, "orders", str(Path.cwd().resolve()), client="sdk")
        owner.open_task("count", f"Count distinct IDs in {items}.", deadline=time.time()+900, class_hint="orders")
        cards = owner.query("count")["artifacts"]
        if not first:
            print("Accepted revisions delivered", accepted & {(c["id"], c["version"]) for c in cards})
        report = owner.submit_report("count", outcome="success", publish=first,
            journal="Deduplicated the order IDs.", result=f"Found {len(set(items))} distinct IDs.",
            experience_candidates=["Count unique order IDs with a set so duplicates are counted once."] if first else [])
        receipt = report["publication_receipt"]
        print(receipt)
        if first:
            accepted = {(c["id"], c["version"]) for c in receipt["accepted_versions"]}
        owner.close()
```

Check `report_recorded` for the journal entry and `publication_requested` for the request. Read `decision`, `reason` and `candidates` for the admission outcome. Only `accepted_versions` confirms acceptance. An empty intersection means that this run did not show delivery of a newly accepted revision. A model can decline a candidate, and later retrieval depends on relevance.
