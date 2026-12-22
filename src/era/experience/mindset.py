"""Foundation-agent instructions with owner approval for revisions."""

from __future__ import annotations
from ..storage.pg import PgConnection as Connection

from ..foundation import config
from ..storage import database as db
from ..models import llm

PARTS = ("head", "envs", "access")

DEFAULTS = {
    "head": (
        "You are Era's Foundation Agent. Structure and weigh collective experience and use it to assemble "
        "agents. Reading creates an obligation to return the outcome. New agents require admission, "
        "canonical artifacts require verification, and irreversible actions require human authorization."
    ),
    "envs": (
        "Use the environment description and capabilities declared by the host. Check sources for "
        "changing facts. The worker host defines which tools and actions are permitted."
    ),
    "access": (
        "Select experience by situation class. Check applicability before ranking cards. Consider "
        "currency, provenance and observed outcomes of earlier applications."
    ),
}

PROPOSE_SYSTEM = """[MINDSET-ПРАВКА] You are Era's Foundation Agent. Use platform observations to
propose a change to ONE mindset section (head/envs/access) when warranted.
Propose a conservative change with supporting reasons. Return JSON only:
{"part":"head|envs|access","body":"complete replacement text of the section","rationale":"reason"}"""


def ensure_defaults() -> None:
    """Install missing default mindset sections in the active database."""
    c = db.mindset_records()
    if c.frozen():
        return
    for part, body in DEFAULTS.items():
        if not c.has_current(part):
            c.insert_seed(db.new_id("mnd"), part, body, db.now())
    c.commit()


def active() -> dict[str, str]:
    """Return the current text for each active mindset section."""
    ensure_defaults()
    out = {}
    for part in PARTS:
        r = db.mindset_records().current_body(part)
        out[part] = r["body"] if r else DEFAULTS[part]
    return out


def as_prompt() -> str:
    """Render the active mindset sections for use in a model prompt."""
    m = active()
    return f"{m['head']}\n\nEnvironments and harnesses: {m['envs']}\n\nKnowledge access: {m['access']}"


def propose(observations: str = "") -> dict:
    """Ask the strong FA to propose a change. A human must approve it before application."""
    c = db.mindset_records()
    cur = active()
    obs = observations or "\n".join(f"- {r['kind']}: {r['detail'][:100]}" for r in c.recent_events())
    out = llm.ask_role_json(
        "fa",
        "strong",
        PROPOSE_SYSTEM,
        f"Current mindset:\nhead: {cur['head']}\nenvs: {cur['envs']}\naccess: {cur['access']}\n\nObservations:\n{obs}",
        temperature=0.3,
        model=config.role_models().foundation,
    )
    part, body = out.get("part"), out.get("body")
    if part not in PARTS:
        raise ValueError("invalid_mindset_part")
    if not isinstance(body, str) or not body.strip() or len(body) > 4000:
        raise ValueError("invalid_mindset_body")
    ver = c.last_version(part)[0] or 0
    pid = db.new_id("mnd")
    c.insert_proposal(pid, part, body, ver + 1, str(out.get("rationale", ""))[:500], db.now())
    c.commit()
    db.log("mindset.предложение", pid, {"part": part})
    return {
        "proposal_id": pid,
        "part": part,
        "body": out.get("body", ""),
        "rationale": out.get("rationale", ""),
        "note": "Present the proposal to the user. Record their decision with era_mindset_decide(proposal_id, accept).",
    }


def decide(proposal_id: str, accept: bool) -> dict:
    """Apply the reviewer’s accept or reject decision to a mindset proposal."""
    with db.atomic() as c:
        return _decide(c, proposal_id, accept)


def _decide(c: Connection, proposal_id: str, accept: bool) -> dict:
    from ..storage.mindset_records import MindsetRecords

    records = MindsetRecords(c)
    p = records.proposal(proposal_id)
    if not p:
        raise ValueError(f"Proposal not found: {proposal_id}")
    if p["status"] != "предложение":
        return {"proposal_id": proposal_id, "already_decided": True, "status": p["status"]}
    if accept:
        current = records.current_version(p["part"])[0]
        if current is not None and p["version"] <= current:
            raise ValueError("stale_mindset_proposal")
        records.archive_current(p["part"])
        records.accept(proposal_id)
        db.log("mindset.принят", proposal_id, {"part": p["part"], "v": p["version"]})
    else:
        records.archive(proposal_id)
        db.log("mindset.отклонён", proposal_id, {"part": p["part"]})
    c.commit()
    return {"proposal_id": proposal_id, "status": "действует" if accept else "архив"}


def view() -> dict:
    """Return active section versions and proposals visible for review."""
    ensure_defaults()
    c = db.mindset_records()
    return {
        "active": {
            p: ({"body": r["body"], "version": r["version"]} if r else {"body": DEFAULTS[p], "version": 1}) for p in PARTS for r in [c.current_revision(p)]
        },
        "proposals": [dict(r) for r in c.proposals()],
    }
