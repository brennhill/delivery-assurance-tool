"""Shape rules shared by Outcome Contract declarations: fields, identifiers, text and digests."""

import hashlib
import json
from collections.abc import Collection
from typing import Any, TypeAlias

from delivery_assurance.platform.documents import STABLE_ID, GateError, matches

# A parsed JSON or YAML object. Declarations stay plain mappings because their normalized form is
# what contract locks and leaf fingerprints digest; each field is validated where it is read.
Declaration: TypeAlias = dict[str, Any]

MAX_DECLARATION_DEPTH = 32
DECLARATION_SCALARS = (str, int, bool, type(None))


def require(condition: object, message: str) -> None:
    """Raise a gate error with ``message`` unless ``condition`` holds."""
    if not condition:
        raise GateError(message)


def mapping(
    value: object, required: Collection[str], optional: Collection[str] = ()
) -> Declaration:
    """Return ``value`` when it is an object with every required and only known fields."""
    if not isinstance(value, dict):
        raise GateError("expected an object")
    missing = sorted(set(required) - value.keys())
    unknown = sorted(value.keys() - set(required) - set(optional))
    require(
        set(required) <= value.keys() <= set(required) | set(optional),
        f"unknown/missing fields: {missing} / {unknown}",
    )
    return value


def ident(value: object) -> str:
    if not isinstance(value, str) or not matches(STABLE_ID, value):
        raise GateError(f"invalid stable identifier: {value!r}")
    return value


def prose(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GateError("expected nonempty text")
    return value


def identifiers(values: object) -> tuple[str, ...]:
    """Return a sorted, duplicate-free tuple from a nonempty list of stable identifiers."""
    if not isinstance(values, list) or not values:
        raise GateError("expected nonempty identifier list")
    result = tuple(sorted(ident(value) for value in values))
    require(len(set(result)) == len(result), "duplicate identifier")
    return result


def named(value: object) -> Declaration:
    """Return a nonempty object whose keys are stable identifiers."""
    if not isinstance(value, dict) or not value:
        raise GateError("expected nonempty named mapping")
    for key in value:
        ident(key)
    return value


def outcome_digest(value: object, kind: str) -> str:
    """Digest canonical JSON under a kind-specific domain separator."""
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(f"outcome:{kind}:1:1\0".encode() + payload).hexdigest()


def versioned(
    data: object, required: Collection[str], optional: Collection[str] = (), version: int = 1
) -> Declaration:
    """Return an object of ``version`` with every required and only known fields."""
    result = mapping(data, ("version", *required), optional)
    require(
        type(result["version"]) is int and result["version"] == version,
        f"expected integer version {version}",
    )
    return result


def validate_tree(value: object, depth: int = 0) -> None:
    """Require string keys, supported scalars and nesting of at most 32 levels."""
    require(depth <= MAX_DECLARATION_DEPTH, "declaration nesting exceeds 32")
    if isinstance(value, dict):
        require(all(isinstance(key, str) for key in value), "mapping keys must be strings")
        for item in value.values():
            validate_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            validate_tree(item, depth + 1)
    else:
        require(type(value) in DECLARATION_SCALARS, "unsupported declaration scalar")
