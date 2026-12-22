"""Independent confirmation of two wordings of a single information request.

No memory, examples, outcome or candidate list is available to either reviewer.
The eligibility check can veto a vote, but can never establish equivalence.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import re

from ..foundation.runtime_io import digest, is_sha256
from .fact_vocabulary import POLICY as VOCABULARY_POLICY, canonical_pair, directed_fact
from .instruction_alignment import ConfirmAlignment, Reader
from .read_policy import simple_question, single_eligible
from .situation_fragments import TaskFragments

_LEGACY_POLICY = "independent-read-paraphrase-v1"
_V2_POLICY = "independent-read-paraphrase-v2/" + VOCABULARY_POLICY
POLICY = "independent-read-paraphrase-v3/" + VOCABULARY_POLICY
SEMANTIC_POLICY = "independent-read-semantic-v1/" + VOCABULARY_POLICY
_SEMANTIC: ContextVar[bool] = ContextVar("era_semantic_read", default=False)
_READ = ("identify", "determine", "find", "retrieve", "locate", "name", "lookup")
_WORDS = re.compile(r"[a-z]+(?: [a-z]+)*")
_CONTROL = frozenset(
    "not no never except exclude excluding unless neither nor without only any none all some either both other "
    "earlier later more less most least new old current previous original prior next former last latest first "
    "before after until since above below required optional forbidden may must shall should can cannot deny allow "
    "and or if else additional alternative different same active inactive open closed true false valid invalid "
    "from by into against for on behalf of with between through as under over "
    "create delete send change update remove transfer make write modify replace cancel grant issue revoke approve reject "
    "one two three four five six seven eight nine ten zero single multiple".split()
)


@contextmanager
def semantic_review(enabled: bool = True) -> Iterator[None]:
    """Permit final FA arbitration only for the owner's non-executable fact lookup."""
    token = _SEMANTIC.set(enabled is True)
    try:
        yield
    finally:
        _SEMANTIC.reset(token)


def _eligible(options: list, text: str, state: dict) -> bool:
    """Check each reading's structure and scope separately, never infer shared meaning."""
    return _well_formed(options, possessive=True) and all(single_eligible(text, {**state, **option}) for option in options)


def _key(p: dict) -> tuple:
    # No scope-specific fragment hash is used to break a tie.
    return (_READ.index(p["goal"].split()[0]), len(p["relation"]), p["relation"], p["goal"])


def _well_formed(options: list, *, possessive: bool = False) -> bool:
    if type(options) is not list or len(options) != 2 or options[0] == options[1]:
        return False
    for option in options:
        if type(option) is not dict or set(option) != {"goal", "relation"}:
            return False
        if not all(type(v) is str and 0 < len(v) <= 240 and (_WORDS.fullmatch(v) or possessive and re.fullmatch(r"[a-z'’ ]+", v)) for v in option.values()):
            return False
        words = option["goal"].split()
        if len(words) < 2 or words[0] not in _READ:
            return False
    return True


def _root(word: str) -> str:
    """Compare inflections for candidate nomination only."""
    base = re.sub(r"(?:ing|ed|s)$", "", word)
    return base if len(base) >= 3 else word


def anchored_modifier(keys: list[tuple[str, str]], text: str, evidence: str | None = None) -> bool:
    """Permit one grounded qualifier for the same directed role to go to a vote."""
    if len(keys) != 2 or not simple_question(text):
        return False
    (subject, _, short), (other, _, long) = (k[1].partition(" to ") for k in sorted(keys, key=lambda x: len(x[1])))
    base, extended = short.split(), long.split()
    if subject != other or len(set(base)) < 2 or len(extended) != len(base) + 1 or base[-1] != extended[-1]:
        return False
    anchors = {_root(w) for w in re.findall("[a-z]+", text.casefold())}
    if evidence is not None:
        anchors.intersection_update(_root(w) for w in re.findall("[a-z]+", evidence.casefold()))
    if not all(_root(w) in anchors for w in base[:-1]):
        return False
    return any(word not in base and _root(word) in anchors and extended[:i] + extended[i + 1 :] == base for i, word in enumerate(extended[:-1]))


def _compatible(options: list, text: str = "") -> bool:
    """Never infer equivalent addresses from overlapping words alone."""
    if not _well_formed(options, possessive=bool(text)):
        return False
    keys = []
    for row in options:
        goal, relation = row["goal"], row["relation"]
        if not directed_fact(goal, relation):
            # A syntactic link may follow the subject if the goal itself
            # independently repeats the complete subject and target.
            left, _, target = relation.partition(" to ")
            subject, _, link = left.rpartition(" ")
            if not re.fullmatch(r"[a-z]{3,}ed", link) or goal.partition(" ")[2] != subject + " " + target:
                return False
            if _root(link) in _CONTROL or link[:-1] in _CONTROL or not directed_fact("identify " + target, relation):
                return False
            relation = subject + " to " + target
            if not directed_fact(goal, relation):
                return False
        keys.append(canonical_pair(goal, relation))
    return keys[0] == keys[1] or bool(text and anchored_modifier(keys, text))


def _legacy_compatible(options: list) -> bool:
    """Reopen earlier signed proposals under the original protocol only."""
    if not _well_formed(options) or any(_CONTROL.intersection(opt["goal"].split()) for opt in options):
        return False
    a, b = options
    if a["goal"].partition(" ")[2] != b["goal"].partition(" ")[2]:
        return False
    if a["relation"] == b["relation"]:
        return True
    # A role paraphrase must retain at least two unique anchors in the same order.
    # Shared directed markers must also keep all shared words on their original sides.
    left, right = (row["relation"].split() for row in options)
    if _CONTROL.intersection(left + right) or left.count("to") > 1 or right.count("to") > 1:
        return False
    shared = set(left).intersection(right) - {"to", "a", "an", "the"}
    if len(shared) < 2 or any(left.count(k) != 1 or right.count(k) != 1 for k in shared):
        return False
    if [k for k in left if k in shared] != [k for k in right if k in shared]:
        return False
    for words in (left, right):
        if "to" in words:
            split = words.index("to")
            if not shared.intersection(words[:split]) or not shared.intersection(words[split + 1 :]):
                return False
    return True


def binary_review() -> bool:
    """Keep both semantic arbitration and ordinary fallback ballots binary in strict mode."""
    return _SEMANTIC.get()


def response_format(request: dict) -> dict:
    """Constrain one independent ballot to its proposed reading pair."""
    fields = {
        "proposal_sha256": {"type": "string", "enum": [request["proposal_sha256"]]},
        "verdict": {"type": "string", "enum": ["equivalent", "different"] if binary_review() else ["equivalent", "different", "uncertain"]},
    }
    schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "era_read_paraphrase_v1", "strict": True, "schema": schema}}


def _request(scope: str, task: str, action: dict, options: list, readings: list, policy: str = POLICY) -> dict:
    payload = dict(policy=policy, scope_sha256=scope, task_sha256=task, action=action, options=options, readings=sorted(readings))
    if policy == SEMANTIC_POLICY:
        payload.update(
            readings=readings,
            reading_roles=["fa", "verifier"],
            block_reason="independent_readings_disagree",
            disagreement_fields=[field for field in ("goal", "relation") if options[0][field] != options[1][field]],
        )
    return dict(proposal_sha256=digest(payload), payload=payload)


def _reviewers(policy: str) -> tuple[Reader, ...]:
    return ("fa",) if policy == SEMANTIC_POLICY else ("fa", "verifier")


def _receipt(request: dict, options: list) -> dict:
    proposal = request["proposal_sha256"]
    policy = request["payload"]["policy"]
    vote = dict(proposal_sha256=proposal, verdict="equivalent")
    receipt = dict(
        method="dual_paraphrase", options=options, proposal_sha256=proposal, confirmations={role: digest([policy, role, vote]) for role in _reviewers(policy)}
    )
    if policy != _LEGACY_POLICY:
        receipt["policy"] = policy
    return receipt


def reconcile(f: TaskFragments, base: dict, a: dict, b: dict, readings: list[str], confirm: ConfirmAlignment | None) -> tuple[dict, dict] | None:
    """Require a bound decision after separate initial readings of the same request."""
    if confirm is None or a["action"] != b["action"] or len(f.items) != 1:
        return None
    if any(base.get(k) for k in ("constraints", "source_conflicts", "batch_restriction", "unresolved_discriminators")):
        return None
    if any(k.startswith("source.") for k in base.get("facts", {})):
        return None
    if any(v for r in (a, b) for k, v in r.items() if k not in {"action", "goal", "relation"}):
        return None
    options = [{k: row[k] for k in ("goal", "relation")} for row in (a, b)]
    text = a["action"]["source_quote"]
    # Like agree(), disable the normalized empty situation's default fallback before eligibility.
    if _SEMANTIC.get() and _eligible(options, text, {**base, "allow_fallback": False}):
        # Keep the original reading order bound to the corresponding role hashes.
        policy = SEMANTIC_POLICY
        chosen = a
    else:
        if not _compatible(options, text):
            return None
        policy = POLICY
        chosen = min((a, b), key=_key)
        options.sort(key=_key)
    request = _request(f.scope_sha256, f.task_sha256, a["action"], options, readings, policy)
    expected = dict(proposal_sha256=request["proposal_sha256"], verdict="equivalent")
    votes = [confirm(role, deepcopy(request)) for role in _reviewers(policy)]
    if not all(type(v) is dict and v == expected for v in votes):
        return None
    return chosen, _receipt(request, options)


def valid(result: dict, receipt: dict) -> bool:
    """Reconstruct the proposal and required decisions from the sealed original task."""
    proof = result["encoding_evidence"]
    review = proof["review"]
    if set(review) != {"action", "coverage", "sources", "binding", "fa", "verifier", "alignment"}:
        return False
    if any(result.get(key) for key in ("constraints", "coverage", "subquestions", "unresolved_discriminators", "allow_fallback")):
        return False
    if review["sources"] or review["coverage"] or proof["constraint_evidence"] or not is_sha256(receipt.get("proposal_sha256")):
        return False
    options = receipt.get("options")
    policy = receipt.get("policy", _LEGACY_POLICY)
    if not isinstance(options, list) or policy not in (POLICY, _V2_POLICY, _LEGACY_POLICY, SEMANTIC_POLICY):
        return False
    action = review["action"]
    if not isinstance(action, dict) or not isinstance(action.get("source_quote"), str):
        return False
    if policy == SEMANTIC_POLICY:
        compatible = _eligible(options, action["source_quote"], result)
    else:
        compatible = _legacy_compatible(options) if policy == _LEGACY_POLICY else _compatible(options, action["source_quote"] if policy == POLICY else "")
    if not compatible or (policy != SEMANTIC_POLICY and sorted(options, key=_key) != options):
        return False
    if options[0] != {key: result[key] for key in ("goal", "relation")}:
        return False
    request = _request(proof["scope_sha256"], proof["task_sha256"], review["action"], options, [review["fa"], review["verifier"]], policy)
    return receipt == _receipt(request, options)


def is_semantic(situation: dict) -> bool:
    """Recognize the semantic receipt. Callers must also validate the full sealed situation."""
    try:
        receipt = situation["encoding_evidence"]["review"]["alignment"]
        return receipt.get("policy") == SEMANTIC_POLICY and valid(situation, receipt)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False
