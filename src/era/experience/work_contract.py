"""Versioned JSON contracts for transferable procedures.

The owner registers a reusable description. A bound invocation carries a different
input each time. Registration supplies neither observations nor a grade. The
small schema dialect below is declarative. It rejects unsupported keywords,
never dereferences URLs, compiles patterns or executes instructions from data.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any
import unicodedata

from ..foundation.runtime_io import canonical, digest

FORMAT = "work-order-v2"
_FIELDS = {"schema", "goal", "relation", "standard", "revision", "operator", "criterion", "constraints", "input_schema", "output_schema"}
_SCALARS = {
    "integer": (int,),
    "number": (int, float),
    "string": (str,),
    "boolean": (bool,),
    "null": (type(None),),
}
_RANGES = {
    "integer": ("minimum", "maximum"),
    "number": ("minimum", "maximum"),
    "array": ("minItems", "maxItems"),
    "string": ("minLength", "maxLength"),
}
_MAX_FIELDS = 128
_MAX_CONTRACT = 32768
_MAX_VALUE_BYTES = 256000
_MAX_TASK_CHARS = 65536  # NetworkOwner.open applies this to the complete text.


def _check(test: bool, error: str = "invalid_order_schema") -> None:
    if not test:
        raise ValueError(error)


def _tree(value: Any, depth: int = 0) -> None:
    """Only plain finite JSON. In particular True is never the integer 1."""
    _check(depth <= 32, "work_order_nesting")
    if type(value) is list:
        for v in value:
            _tree(v, depth + 1)
    elif type(value) is dict:
        for k, v in value.items():
            _check(type(k) is str, "non_json_key")
            _tree(v, depth + 1)
    elif type(value) is float:
        _check(math.isfinite(value), "non_finite_number")
    else:
        _check(type(value) in (str, int, bool, type(None)), "non_json_value")


def _encode(value: object, size: int = _MAX_VALUE_BYTES) -> str:
    _tree(value)
    text = canonical(value)
    _check(len(text.encode("utf8")) <= size, "work_order_too_large")
    return text


def _plain(value: Any, limit: int) -> bool:
    return type(value) is str and 0 < len(value) <= limit and value.strip() == value and value.isprintable()


def _label(value: Any) -> bool:
    """Keep the original spelling, including combining marks in non-Latin scripts."""
    if not _plain(value, 140) or len(value.casefold()) > 240:
        return False
    in_word = False
    for i, char in enumerate(value):
        if char.isalnum() or char == "_":
            in_word = True
        elif i and char in " -":
            in_word = False
        elif not (in_word and unicodedata.category(char).startswith("M")):
            return False
    return True


def _schema(row: dict, level: int = 0) -> None:
    _check(level <= 12 and type(row) is dict and type(row.get("type")) is str)
    kind = row["type"]
    fields = {"type"}
    if kind == "object":
        fields.update(("properties", "required", "additionalProperties"))
        props, required = row.get("properties", {}), row.get("required", [])
        _check(type(props) is dict and len(props) <= _MAX_FIELDS and all(_plain(name, 128) for name in props))
        _check(type(required) is list and all(type(k) is str and k in props for k in required) and len(required) == len(set(required)))
        _check(type(row.get("additionalProperties", False)) is bool)
        for sub in props.values():
            _schema(sub, level + 1)
    elif kind == "array":
        fields.add("items")
        _check("items" in row)
        _schema(row["items"], level + 1)
    else:
        _check(kind in _SCALARS)
        fields.add("enum")
    if kind in _RANGES:
        low, high = _RANGES[kind]
        fields.update((low, high))
        for name in (low, high):
            if name in row:
                if kind in {"integer", "number"}:
                    _check(type(row[name]) in (int, float))
                else:
                    _check(type(row[name]) is int and row[name] >= 0)
        _check(low not in row or high not in row or row[low] <= row[high])
        if kind == "integer" and low in row and high in row:
            _check(math.ceil(row[low]) <= math.floor(row[high]))
    _check(set(row) <= fields, "unsupported_schema_field")
    if "enum" in row:
        choices = row["enum"]
        _check(type(choices) is list and 0 < len(choices) <= _MAX_FIELDS)
        base = {k: v for k, v in row.items() if k != "enum"}
        _check(all(_accepts(base, value) for value in choices))
        _check(len(choices) == len(set(choices)))


def _accepts(row: dict, value: Any) -> bool:
    kind = row["type"]
    if kind == "object":
        if type(value) is not dict or not all(k in value for k in row.get("required", [])):
            return False
        props = row.get("properties", {})
        return all(_accepts(props[k], v) if k in props else row.get("additionalProperties", False) for k, v in value.items())
    if kind == "array":
        if type(value) is not list:
            return False
    elif type(value) not in _SCALARS[kind] or ("enum" in row and value not in row["enum"]):
        return False
    if kind in _RANGES:
        low, high = _RANGES[kind]
        metric = len(value) if kind in ("array", "string") else value
        if (low in row and metric < row[low]) or (high in row and metric > row[high]):
            return False
    return kind != "array" or all(_accepts(row["items"], v) for v in value)


def _matches(row: dict, value: object) -> bool:
    try:
        _encode(value)
    except ValueError:
        return False
    return _accepts(row, value)


@dataclass(frozen=True, slots=True, init=False)
class WorkContract:
    """Immutable owner declaration, constructed via WorkOrder.from_fields.

    Object records are closed by default. Arrays of object records represent
    tables. A manual operator still requires a positively observed capability.
    The host owns the meaning of the criterion and any non-structural checks.
    """

    goal: str
    relation: str
    standard: str
    revision: int
    operator: str
    criterion: str
    constraints: tuple[str, ...]
    contract_sha256: str
    _json: str

    def __init__(self, fields: dict) -> None:
        _check(type(fields) is dict and set(fields) == _FIELDS and fields.get("schema") == FORMAT, "unexpected_work_order_field")
        encoded = _encode(fields, _MAX_CONTRACT)
        # Reconstruct from the immutable copy before validation and registration.
        data = json.loads(encoded)
        for k in ("goal", "relation"):
            _check(_label(data[k]), "invalid_order_label")
        _check(_plain(data["standard"], 63) and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", data["standard"])), "invalid_order_standard")
        _check(_plain(data["operator"], 63) and bool(re.fullmatch(r"[a-z][a-z0-9_]*", data["operator"])), "invalid_order_operator")
        _check(type(data["revision"]) is int and 0 < data["revision"] <= 2**53 - 1, "invalid_order_revision")
        _check(_plain(data["criterion"], 512), "invalid_order_criterion")
        limits = data["constraints"]
        _check(
            type(limits) is list and len(limits) <= 64 and all(_plain(v, 200) for v in limits) and len(limits) == len(set(limits)), "invalid_order_constraints"
        )
        for schema in ("input_schema", "output_schema"):
            _schema(data[schema])
        for k in ("goal", "relation", "standard", "revision", "operator", "criterion"):
            object.__setattr__(self, k, data[k])
        object.__setattr__(self, "constraints", tuple(limits))
        object.__setattr__(self, "contract_sha256", digest(data))
        object.__setattr__(self, "_json", encoded)

    def as_dict(self) -> dict:
        """Decode a fresh copy of the registered contract."""
        return json.loads(self._json)

    @property
    def input_schema(self) -> dict:
        """Return the schema used to validate invocation inputs."""
        return self.as_dict()["input_schema"]

    @property
    def output_schema(self) -> dict:
        """Return the schema used to validate candidate outputs."""
        return self.as_dict()["output_schema"]

    def accepts_input(self, value: object, details: str = "") -> bool:
        """Check the same invocation, including depth and transport limits, as bind()."""
        try:
            self.bind(value, details)
        except ValueError:
            return False
        return True

    def accepts_output(self, value: object) -> bool:
        """Shape only. The caller must separately establish the outcome."""
        return _matches(self.output_schema, value)

    @property
    def anchor(self) -> str:
        # The digest binds both schemas, the operator, constraints and criterion.
        # It is a standard identifier shared by all eligible methods, never a card ID.
        """Identify the complete contract independently of any invocation or card."""
        return f"Use specification {self.standard} revision {self.revision} contract {self.contract_sha256}"

    @property
    def address(self) -> dict:
        """Return the reusable lookup coordinates for this order."""
        return dict(goal=self.goal.casefold(), relation=self.relation.casefold(), constraints=[self.anchor])

    def proposal(self) -> dict:
        """Build beacon metadata for the contract without supplying observations."""
        pre = [dict(fact=k, op="eq", value=v) for k, v in self._requirements().items()]
        return dict(
            schema="beacon-v1",
            address=self.address,
            pre=pre,
            post=[dict(id="output-check", fact="output.matches_reference", op="eq", value=True)],
            dependencies=[],
            coverage=[self.goal],
            observations=[],
        )

    def _requirements(self) -> dict:
        return {
            "source.specification.id": self.standard,
            "source.specification.revision": self.revision,
            "source.specification.contract_sha256": self.contract_sha256,
            "tool." + self.operator + ".available": True,
            "input.matches_schema": True,
        }

    def _prefix(self) -> str:
        return f"{self.goal}. {self.anchor}.\nReusable contract: {self._json}\nInvocation: "

    def bind(self, input_value: object, details: str = "") -> str:
        """Bind fresh JSON input. A complete bound text can be passed through prompt unchanged."""
        _check(type(details) is str and len(details) <= 8192, "invalid_work_order_details")
        # Validate and count the real envelope, including escaped characters and
        # the additional object around the input. One Unicode code point uses at
        # most four UTF-8 bytes, while the host's public limit is in characters.
        payload = _encode({"details": details, "input": input_value}, 4 * _MAX_TASK_CHARS)
        bound = self._prefix() + payload
        _check(len(bound) <= _MAX_TASK_CHARS, "work_order_too_large")
        _check(_accepts(self.input_schema, input_value), "invalid_work_order_input")
        return bound

    def prompt(self, text: str) -> str:
        """Compatibility with the host's idempotent request wrapper and prefix slicing."""
        if text == "":
            return self._prefix()
        bound = text if text.startswith(self._prefix()) else self._prefix() + text
        self.invocation(bound)
        return bound

    def invocation(self, text: str) -> dict:
        """Recover the bound input and details from a matching task."""
        prefix = self._prefix()
        _check(type(text) is str and text.startswith(prefix), "wrong_work_order_scope")
        _check(len(text) <= _MAX_TASK_CHARS, "work_order_too_large")
        raw = text[len(prefix) :]
        try:
            request = json.loads(raw)
        except (ValueError, RecursionError) as err:
            raise ValueError("invalid_work_order_input") from err
        _check(type(request) is dict and set(request) == {"details", "input"}, "unexpected_invocation_field")
        # Reject duplicates, nonfinite floats and any additional decodable data.
        _check(text == self.bind(request["input"], request["details"]), "noncanonical_work_order_input")
        return request

    def facts(self, text: str, *, available: bool) -> dict:
        """Produce values for a trusted host observer. Never install facts into a task here."""
        _check(type(available) is bool, "unobserved_operator_availability")
        self.invocation(text)
        result = self._requirements()
        result["tool." + self.operator + ".available"] = available
        return result
