"""Durable, bounded Solo FA interviews. A turn is scoped to one immutable request."""

from __future__ import annotations

from typing import Callable
from .memory_context import _InterviewBackend
from ..storage.pg import PgConnection
import json
from uuid import uuid4

from ..core.decision_policy import answer_kind
from . import order_binding
from ..foundation.autonomy_journal import canonical, digest
from .network_errors import RequestError

LIMIT = 2
_FIELDS = ["goal", "input", "when", "limits", "action", "check", "evidence", "result", "context"]
_ASK = ["clarify:" + field for field in _FIELDS]
_TABLE = """CREATE TABLE IF NOT EXISTS fa_solo_turns(
    id TEXT PRIMARY KEY, lane TEXT NOT NULL, sid TEXT NOT NULL, task_key TEXT NOT NULL,
    phase TEXT NOT NULL, operation TEXT NOT NULL, signature TEXT NOT NULL, scope TEXT NOT NULL,
    lookup TEXT NOT NULL, round INTEGER NOT NULL, history TEXT NOT NULL, prompt TEXT NOT NULL,
    answer_hash TEXT, response TEXT,
    UNIQUE(lane,phase,operation,round))"""


def install(db: PgConnection) -> None:
    """Initialize persistent records for this adapter."""
    db.execute(_TABLE)


class Clarify(Exception):
    """Stop the *whole* batch before returning a question, including earlier decisions."""

    def __init__(self, question: dict) -> None:
        self.question = question


def _norm(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .!?…。！？")


def _identity() -> str:
    return order_binding.current() or digest(None)


class Interview:
    def __init__(self, direct: _InterviewBackend, key: str, phase: str) -> None:
        self.direct = direct
        self.db = direct.db
        self.binding = (direct.lane, direct.owner._sid(), key, phase)
        self.phase = phase
        self.operation: str | None = None
        self.signature: str | None = None
        self.id: str | None = None
        self.answer_hash: str | None = None
        self.history: list[dict] = []
        self.lookup: dict = {}
        self.cancelled = False

    def begin(self, operation: str, signature: str, lookup: dict | None = None) -> dict | None:
        """Bind an operation and return its saved response on replay."""
        self.operation, self.signature = operation, signature
        self.lookup = lookup or {}
        row = self.db.execute(
            "SELECT sid,task_key,signature,scope,prompt,response FROM fa_solo_turns WHERE lane=? AND phase=? AND operation=? ORDER BY round DESC LIMIT 1",
            (self.binding[0], self.phase, operation),
        ).fetchone()
        if row:
            if tuple(row[:4]) != (*self.binding[1:3], signature, _identity()):
                raise RequestError(409, "operation_payload_changed")
            return json.loads(row[5] or row[4])
        if (
            self.phase == "write"
            and self.db.execute(
                "SELECT 1 FROM fa_solo_turns WHERE lane=? AND sid=? AND task_key=? AND phase=? AND answer_hash IS NULL", self.binding
            ).fetchone()
        ):
            raise RequestError(409, "pending_report_clarification")

        return None

    def resume(
        self, cid: str | None, answer: str | None, kind: str | None = None, *, operation: str | None = None, signature: str | None = None
    ) -> dict | None:
        """Validate the answer against the saved question and restore the interview."""
        if not isinstance(cid, str) or not 1 <= len(cid) <= 128:
            raise RequestError(400, "invalid_clarification_id")
        if answer is None and kind in ("unknown", "decline"):
            answer = kind
        if not isinstance(answer, str) or len(answer) > 4000:
            raise RequestError(400, "invalid_clarification_answer")
        actual = answer_kind(answer) if answer.strip() else "unknown"
        if kind is not None and kind != actual:
            raise RequestError(400, "inconsistent_answer_kind")
        row = self.db.execute(
            "SELECT operation,signature,scope,lookup,history,prompt,answer_hash,response FROM fa_solo_turns "
            "WHERE lane=? AND sid=? AND task_key=? AND phase=? AND id=?",
            (*self.binding, cid),
        ).fetchone()
        if not row:
            raise RequestError(409, "unknown_clarification")
        if row[2] != _identity() or (operation is not None and (operation, signature) != tuple(row[:2])):
            raise RequestError(409, "operation_payload_changed")
        self.id, self.answer_hash = cid, digest([actual, answer])
        self.operation, self.signature = row[:2]
        self.lookup = json.loads(row[3])
        if row[6] is not None:
            if row[6] != self.answer_hash:
                raise RequestError(409, "clarification_answer_changed")
            return json.loads(row[7])
        self.history = json.loads(row[4])
        question = json.loads(row[5])["questions"][0]
        self.history.append(dict(**question, answer_kind=actual, answer=answer.strip()))
        self.cancelled = actual == "decline"

        return None

    def for_item(self, item: int) -> list[dict]:
        """Return the interview history for one contribution."""
        return [entry for entry in self.history if entry["item"] == item]

    def enrich(self, item: dict, index: int) -> dict:
        """Review and persist the same supplemented proposal, still in its original format."""
        for entry in self.for_item(index):
            if entry["answer_kind"] != "content":
                continue
            answer, field = entry["answer"], entry["field"]
            if item.get("type") == "experience" and isinstance(item.get("body"), str):
                if _norm(answer) == _norm(item["body"]):
                    continue
                item = dict(item, body=item["body"] + "\n" + field + ": " + answer)
                continue
            # Keep source quotations and single-statement facts intact. The original
            # journal and a worker clarification have different evidentiary weight.
            if field in ("input", "context"):
                field = "when"
            if field == "evidence" and item.get("evidence"):
                field = "check"
            if field == "result" and item.get("type") == "fact" and item.get("result"):
                field = "when"
            previous = item.get(field, "")
            if isinstance(previous, str) and _norm(previous) != _norm(answer):
                item = {**item, field: (previous + " " + answer).strip()}
        return item

    def _final(self, packet: dict) -> bool:
        if len(self.history) >= LIMIT or any(t["answer_kind"] == "unknown" for t in self.history):
            return True
        answers = [_norm(t["answer"]) for t in self.history]
        known = {_norm(packet[k]) for k in ("task", "done_criteria", "query", "journal", "result") if isinstance(packet.get(k), str)}
        return len(set(answers)) < len(answers) or any(v in known for v in answers)

    def decide(self, ask: Callable[..., dict], stage: str, instruction: str, packet: dict, props: dict, item: int = 0) -> dict:
        """FA selects a gap. A separate, card-blind FA call words the public question."""
        prior = self.for_item(item)
        if prior:
            packet = dict(packet, clarification_history=prior)
        final = self._final(packet)
        if not final:
            # Add closed control values, not another required key. Both strict v1 shapes
            # still work, including callers that only produce ordinary final decisions.
            if self.phase == "write":
                amended = dict(props, decision={"type": "string", "enum": props["decision"]["enum"] + _ASK})
                route = 'set decision to one "clarify:<field>" option and target to the empty string.'
            else:
                options = props["ids"]["items"]["enum"]
                amended = {"ids": {"type": "array", "items": {"type": "string", "enum": options + _ASK}}}
                route = 'return exactly one "clarify:<field>" option in ids and no card IDs.'
            policy = (
                instruction + " If a specific missing detail that the worker could provide would materially "
                "change this decision, ask before deciding. For the most important missing field, "
                + route
                + " Never ask for reassurance, a repeat, the solution "
                "itself, or an answer already in the task, history or evidence. If the worker could not "
                "provide more information, decide now. Do not ask merely because no cards match."
            )
            choice = ask(stage, policy, packet, amended)
            tokens = [choice["decision"]] if self.phase == "write" else choice["ids"]
            missing = [v for v in tokens if v in _ASK]
            if not missing:
                return choice
            if choice.get("target") or len(tokens) != 1:
                raise ValueError("inconsistent_fa_clarification")
            field = missing[0].partition(":")[2]
            if not any(t["field"] == field for t in prior):
                # No arbitrary model text or IDs from the memory search cross this boundary.
                fields = ("task", "done_criteria", "query", "incoming", "journal", "result", "outcome", "clarification_history")
                public = {k: packet[k] for k in fields if k in packet}
                question = ask(
                    "question",
                    "Ask the worker one short, concrete question in their language about the indicated missing "
                    "field. Use only their stated task, input, report and answers. Do not invent facts, quote "
                    "private data, suggest the answer, request secrets or mention cards. Ask only for the "
                    "minimum missing observation or condition, different from any previous question.",
                    dict(**public, mode="solo", phase=self.phase, field=field),
                    {"question": {"type": "string"}},
                )["question"]
                if not any(_norm(t["question"]) == _norm(question) for t in prior):
                    raise Clarify(dict(item=item, field=field, reason="insufficient", question=question))
        return ask(
            stage,
            instruction + " No more questions. Decide now from available facts, including any "
            "answers. Lack of information is neither evidence nor withdrawal. Do not invent facts.",
            packet,
            props,
        )

    def pause(self, question: dict) -> dict:
        """Persist the pending question and return its continuation identifier."""
        cid = "solo-" + uuid4().hex
        turn = len(self.history) + 1
        response = dict(
            state="clarification_required",
            phase=self.phase,
            memory_mode="solo",
            clarification_id=cid,
            round=turn,
            max_rounds=LIMIT,
            questions=[question],
            next=dict(action="report" if self.phase == "write" else "answer_clarification", clarification_id=cid, prompt=question["question"]),
        )
        if self.phase == "read":
            response.update(artifacts=[], advisories=[], ready_to_execute=False, delivery_decision="pending", agent_id=self.direct._task(self.binding[2])[2])
        else:
            response.update(admitted=[], candidates=[], fa_decisions=[], report_accepted=False, publication_dispatched=False)
        self.db.execute(
            "INSERT INTO fa_solo_turns VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
            (cid, *self.binding, self.operation, self.signature, _identity(), canonical(self.lookup), turn, canonical(self.history), canonical(response)),
        )
        return response

    def finish(self, result: dict) -> None:
        """Store the result needed for an idempotent answer replay."""
        if not self.id:
            return
        stored = result
        if result.get("advisories"):
            # Replay only the same, still-visible versions. Never cache private bodies.
            stored = dict(result, advisories=[[v["id"], digest(v)] for v in result["advisories"]])
        changed = self.db.execute(
            "UPDATE fa_solo_turns SET answer_hash=?,response=? WHERE id=? AND answer_hash IS NULL", (self.answer_hash, canonical(stored), self.id)
        )
        if changed.rowcount != 1:
            raise RequestError(409, "clarification_already_answered")
