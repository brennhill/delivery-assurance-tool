"""Derive policy fingerprints from each evaluation's declared inputs and detect stale entries.

An inputs manifest names the files and directories that define each evaluation:

    {"version": 1, "root": ".", "evaluations": {
        "EVAL-001": {"fingerprint": ["checks/readiness.py", "fixtures/readiness"]},
        "OBL-001": {"evaluation": ["tests/test_lease.py"], "configuration": ["pytest.ini"]}}}

A version 1 policy entry is the digest of its ``fingerprint`` inputs. A version 2 obligation's
``evaluation`` and ``configuration`` digests come from inputs of the same names. Digests use
``inputs.input_digest`` over paths relative to ``root``, itself relative to the manifest.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from delivery_assurance.gating.policy.policy_domain import OBLIGATION_POLICY_VERSION, render_policy
from delivery_assurance.platform.digests import input_digest
from delivery_assurance.platform.documents import STABLE_ID, GateError, matches, read_json
from delivery_assurance.traceability.criterion.criterion_service import EVAL_PREFIX

MANIFEST_LIMIT_BYTES = 1024 * 1024
V1_FIELDS = frozenset({"fingerprint"})
V2_FIELDS = frozenset({"evaluation", "configuration"})


@dataclass(frozen=True)
class InputsManifest:
    root: Path
    evaluations: dict[str, dict[str, tuple[str, ...]]]


@dataclass(frozen=True)
class StaleEntry:
    decision: str
    evaluation: str
    field: str
    recorded: object
    derived: str


@dataclass
class FingerprintReport:
    stale: list[StaleEntry] = field(default_factory=list)
    undeclared: list[str] = field(default_factory=list)
    """Required evaluations whose inputs the manifest does not declare."""
    unused: list[str] = field(default_factory=list)
    """Declared evaluations that no decision requires."""
    generated: list[str] = field(default_factory=list)
    """Generated criteria evaluations, fingerprinted by ``criteria --emit-tsf --policy``."""
    refreshed_policy: str = ""


def _evaluation_inputs(ident: object, fields: object) -> dict[str, tuple[str, ...]]:
    """Validate one evaluation's declared input fields and return them as path tuples."""
    if (
        not matches(STABLE_ID, ident)
        or not isinstance(fields, dict)
        or not fields
        or not set(fields) <= V1_FIELDS | V2_FIELDS
        or not all(
            isinstance(paths, list) and paths and all(isinstance(p, str) and p for p in paths)
            for paths in fields.values()
        )
    ):
        raise GateError(
            f"inputs for {ident!r} must map fingerprint, evaluation or configuration "
            "to nonempty path lists"
        )
    return {name: tuple(paths) for name, paths in fields.items()}


def load_inputs(path: Path) -> InputsManifest:
    data = read_json(path, "inputs manifest", max_bytes=MANIFEST_LIMIT_BYTES)
    if (
        not isinstance(data, dict)
        or data.keys() - {"version", "root"} != {"evaluations"}
        or data.get("version") != 1
        or type(data.get("version")) is not int
        or not isinstance(data.get("root", "."), str)
        or not isinstance(data["evaluations"], dict)
    ):
        raise GateError("inputs manifest requires version 1, evaluations and an optional root")
    evaluations = {
        ident: _evaluation_inputs(ident, fields) for ident, fields in data["evaluations"].items()
    }
    return InputsManifest((path.parent / data.get("root", ".")).resolve(), evaluations)


def _derived(manifest: InputsManifest, ident: str, version: int) -> dict[str, str]:
    declared = manifest.evaluations[ident]
    allowed = V1_FIELDS if version == 1 else V2_FIELDS
    if not set(declared) <= allowed:
        raise GateError(
            f"inputs for {ident!r} use {', '.join(sorted(set(declared) - allowed))}, "
            f"not valid for a version {version} policy"
        )
    return {name: input_digest(manifest.root, paths) for name, paths in declared.items()}


def _refresh(
    decision: str, ident: str, entries: dict[str, Any], derived: dict[str, str], version: int
) -> list[StaleEntry]:
    """Replace stale digests in one policy entry and return what changed."""
    stale = []
    if version == 1:
        if entries[ident] != derived["fingerprint"]:
            stale.append(
                StaleEntry(decision, ident, "fingerprint", entries[ident], derived["fingerprint"])
            )
            entries[ident] = derived["fingerprint"]
        return stale
    obligation = entries[ident]
    if not isinstance(obligation, dict):
        raise GateError(f"{decision}/{ident} must be a verification obligation")
    for name, digest in sorted(derived.items()):
        if obligation.get(name) != digest:
            stale.append(StaleEntry(decision, ident, name, obligation.get(name), digest))
            obligation[name] = digest
    return stale


def check_fingerprints(policy_path: Path, manifest: InputsManifest) -> FingerprintReport:
    """Compare every declared evaluation's derived digests with each decision that requires it."""
    policy: Any = read_json(policy_path, "policy")
    version = policy.get("version") if isinstance(policy, dict) else None
    decisions = policy.get("decisions") if isinstance(policy, dict) else None
    if type(version) is not int or version not in (1, OBLIGATION_POLICY_VERSION):
        raise GateError("use a policy with integer version 1 or 2")
    if not isinstance(decisions, dict) or not all(isinstance(d, dict) for d in decisions.values()):
        raise GateError("policy decisions must map decision names to evaluations")
    report = FingerprintReport()
    derived_cache: dict[str, dict[str, str]] = {}
    required: set[str] = set()
    for decision, entries in sorted(decisions.items()):
        for ident in sorted(entries):
            required.add(ident)
            if ident.startswith(f"{EVAL_PREFIX}-"):
                report.generated.append(f"{decision}/{ident}")
                continue
            if ident not in manifest.evaluations:
                report.undeclared.append(f"{decision}/{ident}")
                continue
            if ident not in derived_cache:
                derived_cache[ident] = _derived(manifest, ident, version)
            report.stale.extend(_refresh(decision, ident, entries, derived_cache[ident], version))
    report.unused = sorted(set(manifest.evaluations) - required)
    report.refreshed_policy = render_policy(policy) + "\n"
    return report
