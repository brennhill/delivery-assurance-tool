"""Load decision policies and fingerprint version 2 verification obligations."""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path, PurePosixPath
from typing import Any

from delivery_assurance.platform.documents import (
    FINGERPRINT,
    STABLE_ID,
    GateError,
    matches,
    nonblank_strings,
    read_json,
)

OBLIGATION_POLICY_VERSION = 2
SYSTEM_ASSUMPTION_PREFIX = "system:"
OBLIGATION_FIELDS = frozenset(
    {"property", "assumptions", "subject", "verifier", "configuration", "evaluation"}
)


def valid_verification(scope: object) -> bool:
    if not isinstance(scope, dict):
        return False
    match scope:
        case {"kind": "test", "test": str(test)}:
            return scope.keys() == {"kind", "test"} and bool(test.strip())
        case {"kind": "bounded-model", "bounds": dict(bounds)}:
            return (
                scope.keys() == {"kind", "bounds"}
                and bool(bounds)
                and all(
                    isinstance(key, str) and key.strip() and type(value) is int and value >= 0
                    for key, value in bounds.items()
                )
            )
        case {
            "kind": "implementation-proof",
            "obligations": obligations,
            "assumptions": assumptions,
        }:
            return (
                scope.keys() == {"kind", "obligations", "assumptions"}
                and bool(obligations)
                and nonblank_strings(obligations)
                and nonblank_strings(assumptions)
            )
    return False


@dataclass(frozen=True)
class EvaluationRequirement:
    fingerprint: str
    verification: object = None
    property_ref: str | None = None
    assumptions: tuple[str, ...] = ()


def obligation_fingerprint(ident: str, definition: object) -> str:
    """Validate a version 2 obligation and fingerprint its complete definition."""
    if (
        not isinstance(definition, dict)
        or definition.keys() - {"verification"} != OBLIGATION_FIELDS
    ):
        raise GateError(
            f"invalid verification obligation {ident!r}, expected "
            f"{', '.join(sorted(OBLIGATION_FIELDS))}"
        )
    for field in ("property", "subject", "verifier"):
        value = definition[field]
        if not isinstance(value, str) or not value.strip():
            raise GateError(f"verification obligation {ident!r} requires a versioned {field}")
    for field in ("configuration", "evaluation"):
        if not matches(FINGERPRINT, definition[field]):
            raise GateError(f"verification obligation {ident!r} requires a SHA-256 {field} digest")
    if not nonblank_strings(definition["assumptions"]):
        raise GateError(f"verification obligation {ident!r} requires a list of assumptions")
    if "verification" in definition and not valid_verification(definition["verification"]):
        raise GateError(f"verification obligation {ident!r} has an invalid verification scope")
    payload = {"version": OBLIGATION_POLICY_VERSION, "id": ident, "definition": definition}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def required_evaluations(path: Path, decision: str) -> dict[str, EvaluationRequirement]:
    policy = read_json(path, "policy")
    version = policy.get("version") if isinstance(policy, dict) else None
    if type(version) is not int or version not in (1, OBLIGATION_POLICY_VERSION):
        raise GateError("use a policy with integer version 1 or 2")
    decisions = policy.get("decisions")
    required = decisions.get(decision) if isinstance(decisions, dict) else None
    if not isinstance(required, dict) or not required:
        raise GateError(f"declare required evaluation IDs for decision {decision!r}")
    if version == OBLIGATION_POLICY_VERSION:
        requirements = {}
        for ident, definition in required.items():
            if not matches(STABLE_ID, ident):
                raise GateError(f"declare a stable evaluation ID for {ident!r}")
            fingerprint = obligation_fingerprint(ident, definition)
            requirements[ident] = EvaluationRequirement(
                fingerprint,
                definition.get("verification"),
                definition["property"],
                tuple(definition["assumptions"]),
            )
        return requirements
    for ident, fingerprint in required.items():
        if not matches(STABLE_ID, ident) or not matches(FINGERPRINT, fingerprint):
            raise GateError(
                f"declare a stable evaluation ID and a SHA-256 fingerprint for {ident!r}"
            )
    return {ident: EvaluationRequirement(digest) for ident, digest in required.items()}


def has_system_assumptions(required: dict[str, EvaluationRequirement]) -> bool:
    return any(
        assumption.startswith(SYSTEM_ASSUMPTION_PREFIX)
        for item in required.values()
        for assumption in item.assumptions
    )


def render_policy(value: object, indent: int = 0) -> str:
    """Render parsed JSON while preserving decimal precision in policy metadata."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict) and value:
        rows = [
            f"{json.dumps(key)}: {render_policy(item, indent + 2)}" for key, item in value.items()
        ]
        opening, closing = "{", "}"
    elif isinstance(value, list) and value:
        rows = [render_policy(item, indent + 2) for item in value]
        opening, closing = "[", "]"
    else:
        return json.dumps(value, allow_nan=False)
    padding = " " * (indent + 2)
    return opening + "\n" + padding + (",\n" + padding).join(rows) + "\n" + " " * indent + closing


SENSITIVITY_LEVELS = ("required", "advisory")


@dataclass(frozen=True)
class Fault:
    """A change that the evaluation's check must detect: a source patch or a fixture setting."""

    id: str
    patch: str | None = None
    env: tuple[tuple[str, str], ...] = ()

    def definition(self) -> dict[str, object]:
        if self.patch is not None:
            return {"id": self.id, "patch": self.patch}
        return {"id": self.id, "fixture": {"env": dict(self.env)}}


MAX_GENERATED_MUTANTS = 500
DEFAULT_GENERATED_MUTANTS = 50


@dataclass(frozen=True)
class Generate:
    """Mutants generated from repository Python files, and the share the check must kill."""

    paths: tuple[str, ...]
    min_kill_ratio: Fraction
    max_mutants: int = DEFAULT_GENERATED_MUTANTS


@dataclass(frozen=True)
class Sensitivity:
    level: str
    faults: tuple[Fault, ...]
    generate: Generate | None = None

    @property
    def required(self) -> bool:
        return self.level == "required"


def _fault(ident: str, entry: object) -> Fault:
    if not isinstance(entry, dict) or not matches(STABLE_ID, entry.get("id")):
        raise GateError(f"sensitivity faults for {ident!r} need a stable id")
    fault_id = str(entry["id"])
    if entry.keys() == {"id", "patch"} and isinstance(entry["patch"], str) and entry["patch"]:
        return Fault(fault_id, patch=entry["patch"])
    fixture = entry.get("fixture")
    if (
        entry.keys() == {"id", "fixture"}
        and isinstance(fixture, dict)
        and fixture.keys() == {"env"}
        and isinstance(fixture["env"], dict)
        and fixture["env"]
        and all(isinstance(k, str) and k and isinstance(v, str) for k, v in fixture["env"].items())
    ):
        return Fault(fault_id, env=tuple(sorted(fixture["env"].items())))
    raise GateError(
        f"sensitivity fault {ident}/{fault_id} needs a patch path or a fixture env mapping"
    )


def _required_evaluation_ids(policy: dict[str, Any]) -> set[str]:
    decisions = policy.get("decisions")
    return {
        ident
        for entries_ in (decisions.values() if isinstance(decisions, dict) else ())
        if isinstance(entries_, dict)
        for ident in entries_
    }


def is_repository_path(value: object) -> bool:
    """Return whether ``value`` is a normalized, relative POSIX path inside a repository."""
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        return False
    path = PurePosixPath(value)
    return (
        not path.is_absolute()
        and path.as_posix() == value
        and all(part not in {"", ".", ".."} for part in value.split("/"))
    )


GENERATE_FIELDS = frozenset({"paths", "min_kill_ratio", "max_mutants"})


def _ratio(value: object) -> Fraction | None:
    """Read a kill ratio exactly; floats arrive as ``Decimal`` so 0.8 means exactly 4/5."""
    if not isinstance(value, int | Decimal) or isinstance(value, bool):
        return None
    ratio = Fraction(value)
    return ratio if 0 < ratio <= 1 else None


def _generate(ident: str, entry: object) -> Generate:
    problem = f"sensitivity generate for {ident!r} needs"
    if (
        not isinstance(entry, dict)
        or not {"paths", "min_kill_ratio"} <= entry.keys() <= GENERATE_FIELDS
    ):
        raise GateError(f"{problem} paths and min_kill_ratio, and optionally max_mutants")
    paths = entry["paths"]
    if (
        not isinstance(paths, list)
        or not paths
        or not all(is_repository_path(path) and path.endswith(".py") for path in paths)
        or len(set(paths)) != len(paths)
    ):
        raise GateError(f"{problem} distinct repository-relative .py paths")
    ratio = _ratio(entry["min_kill_ratio"])
    if ratio is None:
        raise GateError(f"{problem} min_kill_ratio above 0 and at most 1")
    limit = entry.get("max_mutants", DEFAULT_GENERATED_MUTANTS)
    if type(limit) is not int or not 1 <= limit <= MAX_GENERATED_MUTANTS:
        raise GateError(f"{problem} max_mutants from 1 to {MAX_GENERATED_MUTANTS}")
    return Generate(tuple(paths), ratio, limit)


def _sensitivity_entry(ident: str, entry: object) -> Sensitivity:
    if (
        not matches(STABLE_ID, ident)
        or not isinstance(entry, dict)
        or not entry.keys() & {"faults", "generate"}
        or entry.keys() - {"level", "faults", "generate"}
        or entry.get("level", "required") not in SENSITIVITY_LEVELS
        or not isinstance(entry.get("faults", []), list)
        or ("faults" in entry and not entry["faults"])
    ):
        raise GateError(
            f"sensitivity for {ident!r} needs a fault list or generate, "
            "and level required or advisory"
        )
    faults = tuple(_fault(ident, fault) for fault in entry.get("faults", []))
    if len({fault.id for fault in faults}) != len(faults):
        raise GateError(f"sensitivity faults for {ident!r} need distinct ids")
    generate = _generate(ident, entry["generate"]) if "generate" in entry else None
    return Sensitivity(entry.get("level", "required"), faults, generate)


def load_sensitivity(path: Path) -> dict[str, Sensitivity]:
    """Read the policy's top-level ``sensitivity`` map; evaluations without an entry have none."""
    policy = read_json(path, "policy")
    entries = policy.get("sensitivity", {}) if isinstance(policy, dict) else None
    if not isinstance(entries, dict):
        raise GateError("policy sensitivity must map evaluation IDs to levels and faults")
    required = _required_evaluation_ids(policy)
    sensitivity = {}
    for ident, entry in entries.items():
        if ident not in required:
            raise GateError(f"sensitivity names {ident!r}, which no decision requires")
        sensitivity[ident] = _sensitivity_entry(ident, entry)
    return sensitivity


MAX_RUNS = 20
"""The most consecutive runs a policy may require of one pytest evaluation."""


def valid_run_count(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_RUNS


def load_runs(path: Path) -> dict[str, int]:
    """Read the policy's top-level ``runs`` map; an evaluation without an entry runs once.

    The map sits outside ``decisions``, so declaring or changing a run count never changes an
    evaluation's fingerprint.
    """
    policy = read_json(path, "policy")
    entries = policy.get("runs", {}) if isinstance(policy, dict) else None
    if not isinstance(entries, dict):
        raise GateError("policy runs must map evaluation IDs to run counts")
    required = _required_evaluation_ids(policy)
    runs = {}
    for ident, count in entries.items():
        if ident not in required:
            raise GateError(f"runs names {ident!r}, which no decision requires")
        if not valid_run_count(count):
            raise GateError(f"runs for {ident!r} must be an integer from 1 through {MAX_RUNS}")
        runs[ident] = count
    return runs


def fault_digest(fault: Fault, policy_dir: Path) -> str:
    """Digest a fault's definition and, for a patch, the patch file's bytes."""
    payload: dict[str, object] = {"fault": fault.definition()}
    if fault.patch is not None:
        try:
            payload["patch_sha256"] = hashlib.sha256(
                (policy_dir / fault.patch).read_bytes()
            ).hexdigest()
        except OSError:
            raise GateError(f"could not read fault patch {fault.patch!r}") from None
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class SignerIdentity:
    """The certificate identity and OIDC issuer that must have signed each evidence record."""

    identity: str
    issuer: str


def load_signing(path: Path) -> SignerIdentity | None:
    """Read the policy's optional top-level ``signing`` requirement."""
    policy = read_json(path, "policy")
    signing = policy.get("signing") if isinstance(policy, dict) else None
    if signing is None:
        return None
    signer = _signer(signing)
    if signer is None:
        raise GateError("policy signing needs a nonblank identity and issuer")
    return signer


def _signer(entry: object) -> SignerIdentity | None:
    if (
        not isinstance(entry, dict)
        or entry.keys() != {"identity", "issuer"}
        or not all(isinstance(value, str) and value.strip() for value in entry.values())
    ):
        return None
    return SignerIdentity(entry["identity"], entry["issuer"])


def approver_identities(policy: object) -> tuple[SignerIdentity, ...] | None:
    """Return the identities that must sign approvals, or None when the policy declares none.

    A declared ``approvers`` list must be nonempty and name a nonblank identity and issuer in
    every entry; anything else is an unusable policy.
    """
    approvers = policy.get("approvers") if isinstance(policy, dict) else None
    if approvers is None:
        return None
    signers = [_signer(entry) for entry in approvers] if isinstance(approvers, list) else []
    if not signers or None in signers:
        raise GateError("policy approvers must list objects with a nonblank identity and issuer")
    return tuple(signer for signer in signers if signer is not None)
