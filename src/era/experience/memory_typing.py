"""Model-assisted conversion of experience into a typed artifact."""

from __future__ import annotations
from era.core.experience_checks import (
    _typify_constraints_retained as _typify_constraints_retained,
    unregistered_environments,
)
from era.core.typing_schema import (
    typing_response_format as typing_response_format,
)
from era.core.channel_keys import PREFIX as CHANNEL_PREFIX

import json
import math

from era.storage import database as db
from era.models import llm
from era.experience.address_convention import ADDRESS_CONVENTION
from era.experience.memory_reads import READABLE, _valid_pre, current_situation
from era.foundation.callcontext import CallContext


# Assign a type before storing an artifact.

TYPING_SYSTEM = """[ТИПИЗАЦИЯ] You are Era's experience encoder. Classify the raw experience and
return metadata only. The runtime preserves the source verbatim. Do not rewrite
body, shorten numbers or names, or drop negations, exceptions, formats or required strings.
Classify by who executes the artifact. Use the protocol value "знание" for
a fact, rule or constraint that is read; "skill" for a procedure executed by
a model; or "tool" for a call contract executed by the runtime.
In addition to a one-line applicability description, return machine preconditions
in pre as a list of {{"tool":"runtime tool name"}} and/or {{"env":"required environment"}}.
An empty list means no tool or environment restriction. Use registered tools only: {tools}.
A library function or an API called inside a tool is not a standalone runtime tool.
Use the actual active harness in the input metadata. If an API is accessible only
inside an environment through its code executor, include the actual harness tool
and environment in pre. Preserve the specific API dependency in preconditions and
leave body intact. Do not substitute an API name, a host tool or [] for this dependency.
An originating environment is metadata, not necessarily a restriction. Add an env only
when the experience actually requires it, and only with the name of an Era execution
environment from the runtime context. A target system, stand, product or service is never an
env: state that dependency in the one-line preconditions and in the beacon facts instead. Naming, formatting and limit rules may
transfer across interfaces. Preserve every explicit real tool or environment
dependency in pre even if that prevents another agent from using the experience.
For subnet give a short functional association within the class (2–4 words,
kebab case), or use an existing key: {subnets}.
Return JSON only: {{"kind":"знание|skill|tool","title":"up to 90 characters",
"preconditions":"one-line conditions","pre":[...],"subnet":"subnet-key","topic":"topic"}}"""


TYPING_PRE_REPAIR = """
The previous JSON failed validation of pre. Exactly one further response is allowed.
Return a JSON object with the same classification fields. pre is an array; each
item must be a nonempty object containing only tool and/or env. Values must be
nonempty strings, never nested arrays or objects. Preserve all actual constraints.
Repairing the shape is no permission to delete a condition, widen applicability
or substitute [] merely to pass validation. Use [] only if the underlying
experience genuinely requires no tool or environment. If the contract cannot
express a condition, do not claim there are no restrictions. Do not add body or
shorten the original experience. Return the instance, not a JSON Schema."""


def _known_typify_response(scope: CallContext, start: int) -> dict | None:
    """Only a single durable, charged, error-free response permits a repair."""
    ids = scope.budget.attempts[start:]
    if not scope.financial_enforcement:
        from era.experience.mutation_ops import standalone_attempts_complete

        if not db.memory_rows().outside_transaction() or len(ids) != 1 or not standalone_attempts_complete(ids):
            return None
        row = db.memory_rows().attempt(ids[0])
        return dict(row) if row and row["status"] == "completed" and not row["error_type"] else None
    if len(ids) != 1 or scope.budget.unknown_cost_n or scope.budget.unknown_tokens_n:
        return None
    store = db.memory_rows()
    if not store.outside_transaction():
        return None
    row = store.attempt(ids[0])
    if not row:
        return None
    value = dict(row)
    if (
        value["status"] != "completed"
        or value["error_type"]
        or value["status_code"] != 200
        or value["finished_at"] is None
        or type(value["cost_usd"]) not in (int, float)
        or not math.isfinite(value["cost_usd"])
        or value["cost_usd"] < 0
        or any(type(value[k]) is not int or value[k] < 0 for k in ("prompt_tokens", "completion_tokens"))
    ):
        return None
    return value


def _typify_runtime_context(env: str) -> tuple[list[str], dict]:
    """Use actual registered harnesses, not only the host executor catalogue.

    The full catalogue preserves explicit cross-environment constraints. The
    active origin harness distinguishes a callable tool from an API nested in it.
    This metadata never changes/normalizes conditions returned by the encoder.
    """
    from era.experience import envs, tools_env

    known = set(tools_env.TOOL_IMPLS)
    active = envs.harness_active(env)
    for row in db.memory_rows().active_harness_tools():
        tools = json.loads(row["tools"])
        if not isinstance(tools, list) or any(not isinstance(tool, str) or not tool.strip() for tool in tools):
            raise ValueError("invalid_registered_harness_tools")
        known.update(tools)
    environment = envs.get(env)
    context = {
        "origin_env": env,
        "active_harness_registered": bool(active),
        "active_harness_tools": active["tools"] if active else [],
        "active_harness_version": active["version"] if active else None,
        "environment_profile": environment["profile"] if environment else "",
    }
    return sorted(known), context


def typify(raw_experience: str, class_key: str, env: str, *, strict_beacon: bool = False, situation: dict | None = None) -> dict:
    """Classify raw experience and validate the model's typed artifact before returning it."""
    situation = current_situation() if situation is None else situation
    strict_beacon = strict_beacon or situation is not None
    scope = llm.current_scope()
    if scope is None:
        with llm.call_scope():
            return typify(raw_experience, class_key, env, strict_beacon=strict_beacon, situation=situation)

    subs = db.memory_rows().subnet_labels(class_key)
    known_tools, runtime_context = _typify_runtime_context(env)
    system = TYPING_SYSTEM.format(tools=", ".join(known_tools), subnets=", ".join(subs) or "(none yet)")
    fact = strict_beacon and raw_experience.startswith("Type: fact\n")
    if strict_beacon:
        system += BEACON_TYPING_SYSTEM
        if raw_experience.startswith("Type: procedure\n"):
            system += PROCEDURE_ADDRESS_RULES
        fmt = typing_response_format()
        if fact:
            from ..core import fact_binding
            from ..core.fact_vocabulary import FACT_VOCABULARY_PROMPT
            from .fact_address_repair import TYPING_SCOPE

            system += fact_binding.FACT_PROMPT + FACT_VOCABULARY_PROMPT + TYPING_SCOPE
            fmt = fact_binding.schema(fmt)
    user = (
        f"Originating environment (context only): {env}\n"
        f"Class: {class_key}\nActual runtime context: "
        + json.dumps(runtime_context, ensure_ascii=False, sort_keys=True)
        + f"\nRaw experience:\n{raw_experience}"
    )
    if strict_beacon:
        from era.experience import beacon

        known_addresses = []
        known_artifacts = []
        typed_situation = beacon.normalize_situation(situation) if situation is not None else None
        for row in db.memory_rows().active_artifacts():
            if row["status"] not in READABLE:
                continue
            try:
                meta = beacon.validate_metadata(json.loads(row["beacon_json"]))
                known_addresses.append(meta["address"])
                if (
                    row["class_key"] == class_key
                    or typed_situation
                    and meta["address"]["goal"] == typed_situation["goal"]
                    and meta["address"]["relation"] == typed_situation["relation"]
                ):
                    known_artifacts.append({"artifact_id": row["id"], "version": row["version"], "title": row["title"], "kind": row["kind"], "beacon": meta})
            except (ValueError, TypeError, KeyError):
                continue
        user += "\nAdmitted functional addresses: " + json.dumps(known_addresses, ensure_ascii=False)
        user += "\nKnown references (propose only justified dependencies): " + json.dumps(known_artifacts, ensure_ascii=False)
        if situation is not None:
            user += "\nTyped situation: " + json.dumps(beacon.normalize_situation(situation), ensure_ascii=False)
    from .work_order import proposed_type

    start = len(scope.budget.attempts)
    declared = proposed_type(raw_experience) if strict_beacon and not fact else None
    out = declared or (
        llm.ask_role_json("fa", "fast", system, user, repair_json=False, response_format=fmt)
        if strict_beacon
        else llm.ask_role_json("fa", "fast", system, user)
    )
    if not _valid_pre(out.get("pre")):
        if strict_beacon:
            # A strict settled response is validated once. This contract does
            # not authorize an additional semantic request or silent repair.
            raise ValueError("invalid_typified_preconditions")
        original_pre = out.get("pre")
        initial = out.copy()
        proof = _known_typify_response(scope, start)
        db.log("типизация.отклонена", class_key, {"reason": "invalid_preconditions"})
        if proof is None:
            raise ValueError("invalid_typified_preconditions")
        db.log("типизация.повтор-запрошен", class_key, {"reason": "invalid_preconditions", "previous_attempt_id": proof["id"], "max_extra_requests": 1})
        start = len(scope.budget.attempts)
        # Shared reservations/deadline; the tighter call cap prevents even a
        # transport or JSON retry from expanding this one repair request.
        with llm.call_scope(max_calls=scope.budget.calls + 1):
            with llm.model_role("fa"):
                raw = llm._call_model(proof["model"], system + TYPING_PRE_REPAIR, user)
            try:
                out = llm._extract_object(raw)
            except llm.LLMJSONError as exc:
                llm._mark_json_failure(exc)
                raise
        if _known_typify_response(scope, start) is None:
            raise llm.LLMBudgetError("Typify repair response accounting is incomplete")
        if out.get("kind", "skill") != initial.get("kind", "skill"):
            raise ValueError("kind_changed_during_pre_repair")
        if _valid_pre(out.get("pre")) and not _typify_constraints_retained(original_pre, out["pre"]):
            db.log("типизация.отклонена", class_key, {"reason": "repair_constraint_loss"})
            raise ValueError("invalid_typified_preconditions")
        out = {**initial, "pre": out.get("pre")}
    kind = out.get("kind", "skill")
    if kind not in ("знание", "skill", "tool"):
        kind = "skill"
    pre = out.get("pre")
    if not isinstance(pre, list) or not _valid_pre(pre):
        db.log("типизация.отклонена", class_key, {"reason": "invalid_preconditions"})
        raise ValueError("invalid_typified_preconditions")
    if any(cond.get("tool") not in known_tools for cond in pre if "tool" in cond):
        # Never silently remove a requirement, substitute a host tool, or store
        # an apparently readable lesson that names a non-existent callable.
        db.log("типизация.отклонена", class_key, {"reason": "unregistered_runtime_tool_preconditions"})
        raise ValueError("unregistered_typified_tool_preconditions")
    from . import envs

    if bad_env := unregistered_environments(pre, lambda name: envs.get(name) is not None):
        # An env names an execution environment, not a target system. Such a card could never be delivered.
        db.log("типизация.отклонена", class_key, {"reason": "unregistered_runtime_environment_preconditions", "environments": bad_env[:8]})
        raise ValueError("unregistered_typified_environment_preconditions")
    result = {
        "kind": kind,
        "title": str(out.get("title", raw_experience[:90])).strip()[:200],
        "body": raw_experience,
        "preconditions": str(out.get("preconditions", "")).strip(),
        "pre": pre,
        "subnet": str(out.get("subnet", "")).strip()[:60],
        "topic": str(out.get("topic", class_key.split(".")[0])),
    }
    if strict_beacon:
        raw_beacon = out.get("beacon")
        if not isinstance(raw_beacon, dict) or "channel_evidence" in raw_beacon or "claim" in raw_beacon:
            raise ValueError("invalid_beacon_metadata")
        result["beacon"] = beacon.validate_metadata(raw_beacon)
        if fact and kind == "знание" and out.get("claim") is not None:
            try:
                result["beacon"]["claim"] = fact_binding.issue(raw_experience, out["claim"], result["beacon"])
            except (TypeError, KeyError, ValueError):
                db.log("типизация.факт", class_key, {"reason": "unbound_fact"})
            else:
                result["beacon"] = _repair_fact_address(scope, start, class_key, raw_experience, out["claim"], result["beacon"])
        if any(isinstance(c, str) and c.strip().casefold().startswith(CHANNEL_PREFIX) for c in raw_beacon["address"]["constraints"]):
            raise ValueError("channel_requires_evidence")
    return result


def _repair_fact_address(scope: CallContext, start: int, class_key: str, body: str, draft: dict, meta: dict) -> dict:
    """One optional, settled FA request for a bound fact with unusable routing labels."""
    from ..core import fact_vocabulary
    from . import fact_address_repair

    address = meta["address"]
    pair = address["goal"], address["relation"]
    issue = fact_vocabulary.address_error(*pair)
    if not issue or not fact_vocabulary.repairable_pair(*pair):
        return meta
    if scope.budget.calls >= scope.max_calls or scope.budget.tokens >= scope.max_tokens or scope.remaining_s() <= 0:
        return meta
    proof = _known_typify_response(scope, start)
    if proof is None:
        return meta
    info = {"reason": issue["reason"], "previous_attempt_id": proof["id"], "max_extra_requests": 1}
    db.log("типизация.факт.запрос", class_key, info)
    start = len(scope.budget.attempts)
    with llm.call_scope(max_calls=scope.budget.calls + 1):
        revised = fact_address_repair.request(meta, body, draft, issue, proof["model"])
    settled = _known_typify_response(scope, start)
    if settled is None:
        raise llm.LLMBudgetError("Fact address repair response accounting is incomplete")
    db.log("типизация.факт.ответ", class_key, dict(info, attempt_id=settled["id"], accepted=revised is not None))
    # The ordinary admission guard rejects the original malformed labels.
    return revised or meta


BEACON_TYPING_SYSTEM = (
    ADDRESS_CONVENTION
    + """
Add a beacon field encoding the beacon-v1 contract:
{"schema":"beacon-v1","address":{"goal":"stable functional goal","relation":"relationship structure",
"constraints":["distinguishing constraint"]},"pre":[{"fact":"observed fact","op":"eq","value":true}],
"post":[{"id":"stable-condition-id","fact":"local result","op":"eq","value":true}],
"dependencies":[{"artifact_id":"exact known ID","version":1}],"coverage":["role in the solution"]}.
For a required or prohibited delivery channel in address.constraints use an object instead of a string:
{"constraint":"full qualifying phrase","channel":"name exactly as it occurs in this phrase","mode":"required"}.
Use mode "forbidden" for explicit prohibitions. Preserve the polarity and only bind the channel
of this action. Never turn examples, history or optional methods into requirements. Other constraints
remain separate strings. Keep qualifications and exceptions. Never copy an internal channel:v1: key.
Every goal, relation, constraint, fact, id and coverage label is a nonempty
string of at most 240 characters EACH. Labels are compared without regard to case and
are stored in lower case, so a label cannot carry a case-sensitive literal. Put such a
literal (a code, an identifier, a currency such as RUB) in the value of a fact, for example
{"fact":"currency code","op":"eq","value":"RUB"}, because values keep their case.
Use a short relationship label; the
source retains the full experience. A functional address describes a recurring
structure. Reuse an accepted equivalent address; create a new one only for a
meaningful distinction. Do not use a task, product or tool name as an address.
For an observation of a signed public catalogue, encode the documented application
as source.app.id and the full request method and path as public api catalogue endpoint.
Use eq and the exact observed values. These describe the scope of the past documentation
read. They do not establish current permissions, availability or execution of listed methods.
Keep any additional restrictions explicit. Never infer a signed read from a suggestion.
Machine pre must preserve semantic conditions; an environment or tool name alone
is insufficient. Never treat an unknown fact as true. post describes the local
result of applying this lesson, with at least one uniquely identified condition.
The source and conditions must agree. Empty pre is valid only for an
unconditional rule. Include dependencies only for explicitly justified, admitted
IDs and exact versions. Do not invent links or make all sources mandatory.
For knowledge, post checks the claim locally, including whether it is current;
task success alone does not award practice. Values may be strings, numbers or
booleans. Null cannot confirm a fact. The operators are eq, ne, in, gte, lte and
exists. Use op="eq", value=true when truth is required and op="eq", value=false
when falsity is required. exists checks for the presence of a known non-null
value: false, 0 and "" satisfy it. A missing or null fact is unknown, even for
exists and eq false. Preserve the original requirement. Do not substitute exists
for truth, invent a boolean default or remove conditions to gain applicability.
Ground required facts and their values in the source and context.
Separate the action, its applicability, and the steps to perform it:
- address.constraints are only independent restrictions on HOW a caller must request this
  operation, such as a mandatory delivery channel, output format or calculation method.
  A selectable way to produce a result belongs here only. Do not duplicate the choice as
  an input fact in pre. Preserve separate prerequisites such as source format, supported
  capabilities, or a required value of an explicitly named field, even when they happen
  to share a value with the requested output. Use [] if there are no restrictions. A scope, a
  typed threshold or another fact in pre is not an extra verbatim routing constraint.
- pre is the complete set of independent applicability conditions. Keep every genuine
  prerequisite. When a named field and its prose express the same condition, encode
  it once under its exact field key with its operator, type and value. The subject naming
  that field is not an additional boolean. Do not invent tool access or input properties.
- Operations the worker is told to carry out (including collecting inputs and checking
  results) belong in the procedure preserved by the runtime. Never convert an instruction
  to perform a check into an assertion that the check has already succeeded. Preserve
  testable outputs in post and the operations contributed by the skill in coverage.
For a prerequisite tied to a specific named source use source.<kind>.id with op eq or in
and its exact case-sensitive name. Never infer access from the name.
Use declared.<type>.<owner>.<attribute> for new instruction-only scalar parameters.
Type is string, number, boolean or identifier. Owner and attribute are lowercase Unicode identifiers.
Never use declared fields for resource state, privileges or approvals.
Optional observations bind pre/post facts to verifiable reads:
[{"fact":"exact matching fact","source":{"kind":"resource_json","path":"relative.json"},
"selector":["field"],"predicate":"scalar","ttl_seconds":30}].
For public environments use source={"kind":"public_query","app":"public name","operation":"operation",
"arguments":{"parameter":{"literal":"known value"}}}; a public_ref:["supervisor","email"]
from the original public task may replace literal. Ground the exact method, path,
parameters and meaning of each observation in the journal. Only GET is supported.
Predicates are scalar, count (length of the selected array) and complete_collection.
The latter requires independent total_selector and offset_selector values from
the source. Completeness is true only when offset=0 and len(items)=total. A single
page without this evidence proves nothing about completeness. An arbitrary value
or successful command exit is not evidence of the semantic result. If no reliable
binding exists, return observations:[] and leave the condition unknown until a
supported adapter can observe it.
"""
)

PROCEDURE_ADDRESS_RULES = """
When indexing a structured procedure distinguish the caller's requirement from
the implementation that satisfied it. Read goal and when first. For an explicit
input selection rule in when, copy the caller's wording once. Never append its
implementation or a restatement from action, check or evidence as a second
constraint. The caller need not know the solution to ask for it. A chosen step
belongs in the procedure, even if phrased as an imperative. Retain all distinct
mandatory methods and restrictions, and preserve applicability conditions in pre.
"""
