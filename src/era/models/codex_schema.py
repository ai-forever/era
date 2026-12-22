"""Select native structured output for small flat records; validate full contracts locally."""

from functools import lru_cache
from fractions import Fraction
import json
from collections.abc import Iterator
from typing import Protocol


class _SchemaValidator(Protocol):
    def is_valid(self, instance: object) -> bool:
        """Test the instance against the compiled local schema."""
        ...

    def validate(self, instance: object) -> None:
        """Raise a validation error for an invalid instance."""
        ...

    def iter_errors(self, instance: object) -> Iterator[Exception]:
        """Iterate all validation failures for the instance."""
        ...


def native_flat_schema(schema: dict | bool) -> bool:
    """Larger or nested schemas travel verbatim in the input to the same Codex turn."""
    if not isinstance(schema, dict) or set(schema) != {"type", "properties", "required", "additionalProperties"}:
        return False
    fields = schema["properties"]
    if (
        schema["type"] != "object"
        or schema["additionalProperties"] is not False
        or not isinstance(fields, dict)
        or not 1 <= len(fields) <= 100
        or not isinstance(schema["required"], list)
        or not all(isinstance(item, str) for item in schema["required"])
        or set(schema["required"]) != set(fields)
        or len(schema["required"]) != len(fields)
    ):
        return False
    return all(
        isinstance(name, str)
        and len(name) <= 128
        and isinstance(leaf, dict)
        and set(leaf) == {"type"}
        and leaf["type"] in ("string", "number", "integer", "boolean", "null")
        for name, leaf in fields.items()
    )


@lru_cache(maxsize=64)
def compiled_schema(encoded: str) -> _SchemaValidator:
    """Compile and cache a JSON Schema validator with local reference resolution."""
    from jsonschema import Draft202012Validator, validators
    from jsonschema.exceptions import SchemaError, ValidationError
    from referencing import Registry
    from ..foundation.llm_errors import LLMConfigError

    original = json.loads(encoded)
    dialect = Draft202012Validator.META_SCHEMA["$id"]
    if isinstance(original, dict) and original.get("$schema", dialect) != dialect:
        raise LLMConfigError("Unsupported strict response schema dialect")
    try:
        Draft202012Validator.check_schema(original)
    except SchemaError:
        raise LLMConfigError("Invalid strict response schema") from None

    def multiple_of(validator: Draft202012Validator, divisor: object, value: object, schema: object) -> Iterator[ValidationError]:
        if validator.is_type(value, "number"):
            # JSON decimal arithmetic: 0.3 is exactly three multiples of 0.1.
            if Fraction(str(value)) % Fraction(str(divisor)):
                yield ValidationError("Number is not an exact multiple")

    local_validator = validators.extend(Draft202012Validator, {"multipleOf": multiple_of})
    return local_validator(original, registry=Registry())


def check_local(value: dict | list | str | int | float | bool | None, original: dict | bool) -> None:
    """Validate the supplied value locally against its original schema."""
    from referencing.exceptions import Unresolvable
    from ..foundation.llm_errors import LLMSchemaError

    # An empty registry prevents an external reference from accessing the network.
    try:
        valid = compiled_schema(json.dumps(original, sort_keys=True, allow_nan=False)).is_valid(value)
    except (Unresolvable, RecursionError):
        valid = False
    if not valid:
        raise LLMSchemaError("Model output does not satisfy the original Era response schema")
