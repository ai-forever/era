# Record a report and request publication

Start with the [setup guide](setup.en.md). Use its installed interpreter and `owner-session.json`. Each example can use a separate fresh profile or follow the previous example after the prior owner session has closed. [Русская версия](publication.md)

## An ordinary Codex chat

Run the following calls in the current chat, with an absolute configuration path in an actual installation. Reuse the same task key. The report file is a UTF-8 JSON object with the actual outcome, journal and result, such as `{"outcome":"success","journal":"Compared all three IDs.","result":"Found two distinct IDs."}`.

```text
python -m era.hosts.desktop_session --config owner-session.json status
python -m era.hosts.desktop_session --config owner-session.json ask --task-key orders-1 --text "How many distinct IDs are in A1, A1, B2?"
python -m era.hosts.desktop_session --config owner-session.json finish --task-key orders-1 --report-file report.json
```

The empty memory can return no cards. An ordinary chat's successful finish records the unverified outcome claim. The receipt contains `report_recorded`, `outcome_verification=unverified_claim`, `publication=not_requested`, `publication_requested=false` and an empty `accepted_versions`. An identical finish reads the recorded response.

## The managed terminal

```text
era-terminal chat --config /absolute/path/to/owner-session.json --project . --worker-use-existing-login
```

Enter `/era status` and check `host.publication_mode=request_on_report`. Ask the worker to use Era, count the distinct IDs in A1, A1, B2, and submit any useful experience for review. The worker opens the task, queries the memory and calls `report_result`. The terminal reports `publication_receipt` at the end of the turn. It is null if the worker has finished without a report.

## A Python adapter

```python
import sys
import time
import uuid
from pathlib import Path
from era.hosts.standalone_session import StandaloneSession

with StandaloneSession(sys.argv[1]) as owner:
    owner.start(uuid.uuid4().hex, "order-example", str(Path.cwd().resolve()), client="python-adapter")
    for publish in (False, True):
        task = uuid.uuid4().hex
        owner.open_task(task, "How many distinct IDs are in A1, A1, B2?", deadline=time.time() + 900)
        cards = owner.query(task)["artifacts"]
        numbers = ["A1", "A1", "B2"]
        count = len(set(numbers))
        assert count == 2
        report = owner.submit_report(task, outcome="success", publish=publish,
            journal=f"Python checked three IDs. Received {len(cards)} cards.",
            result=f"Found {count} distinct IDs.",
            experience_candidates=["Compare the list size with the set size when checking distinct IDs."])
        print(report["publication_receipt"])
    owner.close()
```

In Bastion the SDK requests publication by default. A request can depend on the learning policy, outcome and borrow. Model-backed admission may incur provider charges. Read `report_recorded` for the worker report, `publication_requested` for the request, and the decision and `reason` for holds and rejections. `candidates` gives individual outcomes, including skipped duplicates and panel rejections. Only `accepted_versions` lists newly admitted revisions.

A related change needs at least two of the three judges’ votes. Independent new material can enter directly. In Solo the FA decides alone. In Anarchy it classifies each valid contribution. Check network `admitted` entries for accepted versions and `advisories` for subsequent Solo or Anarchy reads. [Answer FA questions](network.en.md)
