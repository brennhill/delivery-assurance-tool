"""Protected controller boundary: receipt-store observations and the TSF leaf validator bridge."""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_domain import (
    ObservationAuthority,
    SemanticResult,
)
from delivery_assurance.outcomes.contract.contract_domain import Admission
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    identifiers,
    mapping,
    outcome_digest,
    prose,
    require,
    versioned,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_service import (
    contained,
    read_document,
)
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    CompiledLeaf,
    compile_outcomes,
    leaf_clause,
)
from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
    ApprovedInput,
    ObservedAssertion,
    PhaseScope,
    TrustedEvidence,
    evaluate_leaf,
)
from delivery_assurance.platform.documents import FINGERPRINT, GateError, matches

RECEIPT_FIELDS = (
    "receipt_id",
    "issuer",
    "proof",
    "adapter",
    "adapter_digest",
    "definition",
    "candidate",
    "candidate_components",
    "environment",
    "input_digest",
    "selector",
    "scenario",
    "mode",
    "run_id",
    "phase",
    "started_at",
    "finished_at",
    "execution",
    "observations",
    "artifacts",
)
CapabilityValidator = Callable[[Declaration, object, Declaration, dict[str, str]], object]
"""Recheck one capability payload: (proof, payload, receipt, artifact paths) -> True."""


def leaf_validator(  # noqa: PLR0913, PLR0917 — the documented controller interface.
    admission: Admission,
    leaf: CompiledLeaf,
    scope: PhaseScope,
    trusted: TrustedEvidence,
    artifact_dir: Path,
    results: Path | None,
) -> tuple[float, list[Exception | Warning]]:
    """Bridge a protected controller to the existing TSF score/completion protocol.

    ``admission`` and ``scope`` must be from protected inputs, not validator config
    copied from candidate files. The caller owns append-only artifact storage.
    """
    require(leaf in compile_outcomes(admission, scope.decision), "unknown/stale compiled leaf")
    report = evaluate_leaf(admission, leaf, scope, trusted)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": leaf.id,
        "candidate": scope.candidate,
        "environment": scope.environment,
        "fingerprint": leaf.fingerprint,
        "operation": leaf.operation,
        "clause": leaf.clause,
        "phase": scope.decision,
        "outcome": report.status,
        "verdict": report.verdict,
        "contradictions": report.contradictions,
        "incomplete": report.incomplete,
        "observed_artifacts": report.evidence,
        "predicates": [asdict(item) for item in report.predicates],
    }
    artifact = artifact_dir / (outcome_digest(payload, "clause-report").split(":", 1)[1] + ".json")
    body = json.dumps(payload, sort_keys=True) + "\n"
    if artifact.exists():
        require(artifact.read_text(encoding="utf-8") == body, "artifact digest collision")
    else:
        with artifact.open("x", encoding="utf-8") as output:
            output.write(body)
    if results is not None:
        result: dict[str, object] = {
            key: payload[key]
            for key in ("id", "candidate", "fingerprint", "environment", "outcome", "verdict")
        }
        result["evidence"] = str(artifact)
        with results.open("a", encoding="utf-8") as output:
            output.write(json.dumps(result) + "\n")
    return float(report.status == "pass"), []


def _artifact_paths(root: Path, receipt: Declaration) -> dict[str, str]:
    require(isinstance(receipt["artifacts"], dict) and receipt["artifacts"], "missing artifacts")
    paths = {}
    for key, artifact in receipt["artifacts"].items():
        mapping(artifact, ("ref", "sha256"))
        path = contained(root, artifact["ref"])
        require(path.is_file() and matches(FINGERPRINT, artifact["sha256"]), "artifact unavailable")
        with path.open("rb") as stream:
            actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
        require(actual == artifact["sha256"], "artifact altered")
        paths[key] = str(path)
    return paths


class ProtectedFileEvidence:
    """Read attested receipts from a controller-owned filesystem store.

    This store must not be writable by candidate code or ordinary runners. The
    issuer attests native outcomes before publishing; this class verifies scope,
    artifact integrity and definitions but does not by itself establish issuer trust.
    """

    def __init__(  # noqa: PLR0913 — the documented controller interface.
        self,
        admission: Admission,
        root: Path | str,
        approved_inputs: Mapping[tuple[PhaseScope, str], ApprovedInput],
        maximum_age_seconds: int,
        now: Callable[[], datetime],
        *,
        capability_validators: Mapping[str, CapabilityValidator] | None = None,
        observation_authorities: Mapping[tuple[str, str], ObservationAuthority] | None = None,
    ) -> None:
        self.admission = admission
        self.root = Path(root).resolve(strict=True)
        require(self.root.is_dir(), "protected receipt root is not a directory")
        self.approved_inputs = approved_inputs
        require(
            type(maximum_age_seconds) is int and maximum_age_seconds > 0,
            "invalid receipt freshness",
        )
        self.maximum_age_seconds = maximum_age_seconds
        self.now = now
        self.capability_validators = dict(capability_validators or {})
        self.observation_authorities = dict(observation_authorities or {})

    @staticmethod
    def receipt_name(proof: str, scope: PhaseScope, run_id: str | None = None) -> str:
        """Name the one receipt a proof may have in ``scope``."""
        key = [proof, scope.candidate, scope.environment, scope.decision]
        if run_id is not None:
            key.append(run_id)
        return outcome_digest(key, "receipt-key").split(":", 1)[1] + ".json"

    def observe(self, leaf: CompiledLeaf, scope: PhaseScope) -> tuple[ObservedAssertion, ...]:
        clause = leaf_clause(self.admission, leaf)
        names = {row["proof"] for row in clause["proofs"][scope.decision]}
        names.update(
            row["proof"]
            for row in clause["negative"]
            if self.admission.proofs[row["proof"]]["decision"] == scope.decision
        )
        result: list[ObservedAssertion] = []
        for name in sorted(names):
            try:
                result.extend(self._observations(name, scope))
            except (GateError, OSError, ValueError, TypeError, KeyError, RecursionError):
                # Missing/invalid evidence remains incomplete, without substituting expected values.
                continue
        return tuple(result)

    def _receipt(self, name: str, scope: PhaseScope) -> Declaration:
        approved = self.approved_inputs[scope, name]
        generation = approved.execution.run_id if approved.execution is not None else None
        receipt = versioned(
            read_document(contained(self.root, self.receipt_name(name, scope, generation))),
            RECEIPT_FIELDS,
            ("capabilities",),
        )
        proof = self.admission.proofs[name]
        expected = {
            "issuer": approved.issuer,
            "adapter_digest": approved.adapter_digest,
            "input_digest": approved.input_digest,
            "candidate_components": approved.candidate_components,
            "proof": name,
            "adapter": proof["adapter"],
            "definition": self.admission.definition_digests[name],
            "candidate": scope.candidate,
            "environment": scope.environment,
            "selector": proof["selector"],
            "scenario": proof["scenario"],
            "mode": proof["mode"],
            "phase": scope.decision,
            "execution": "completed",
        }
        require(
            all(receipt[key] == value for key, value in expected.items()),
            "receipt scope/inputs mismatch",
        )
        for digest_field in ("definition", "adapter_digest", "input_digest"):
            require(matches(FINGERPRINT, receipt[digest_field]), f"invalid {digest_field}")
        prose(receipt["receipt_id"])
        prose(receipt["run_id"])
        if generation is not None:
            require(receipt["run_id"] == generation, "receipt execution generation mismatch")
        return receipt

    def _check_times(self, receipt: Declaration) -> None:
        started = datetime.fromisoformat(receipt["started_at"])
        finished = datetime.fromisoformat(receipt["finished_at"])
        now = self.now()
        require(
            started.tzinfo is not None and finished.tzinfo is not None and now.tzinfo is not None,
            "receipt timestamp not timezone-aware",
        )
        require(
            started <= finished <= now
            and (now - finished).total_seconds() <= self.maximum_age_seconds,
            "receipt stale or invalid times",
        )

    def _check_capabilities(
        self, proof: Declaration, receipt: Declaration, paths: dict[str, str]
    ) -> set[str]:
        capability_payloads = receipt.get("capabilities", {})
        required = set(proof.get("requires", ()))
        require(
            isinstance(capability_payloads, dict) and set(capability_payloads) == required,
            "capability receipt mismatch",
        )
        for capability in required:
            validator = self.capability_validators.get(capability)
            require(
                validator is not None
                and validator(proof, capability_payloads[capability], receipt, paths) is True,
                f"unverified evidence capability {capability}",
            )
        return required

    def _semantic_result(
        self, name: str, scope: PhaseScope, receipt: Declaration, paths: dict[str, str]
    ) -> SemanticResult | None:
        proof = self.admission.proofs[name]
        definition = proof.get("semantic")
        if definition is None:
            return None
        approved = self.approved_inputs[scope, name]
        expected = approved.execution
        if expected is None:
            return None
        require(
            expected.candidate == scope.candidate
            and expected.environment == scope.environment
            and expected.phase == scope.decision
            and expected.candidate_components == approved.candidate_components
            and expected.input_digest == approved.input_digest
            and expected.run_id == receipt["run_id"]
            and expected.boundaries == tuple(proof["observes"]),
            "unapproved semantic execution scope",
        )
        authority = self.observation_authorities.get(
            (definition["adapter"], definition["predicate"])
        )
        if authority is None:
            return None
        semantic = authority.verify(
            definition,
            expected,
            {name: path for name, path in paths.items() if name.startswith("observation-")},
        )
        observed = semantic.observation.observed_at
        require(
            observed.tzinfo is not None
            and datetime.fromisoformat(receipt["started_at"]) <= observed <= self.now()
            and (self.now() - observed).total_seconds() <= self.maximum_age_seconds,
            "authoritative observation stale or outside execution",
        )
        return semantic

    def _observations(self, name: str, scope: PhaseScope) -> list[ObservedAssertion]:
        receipt = self._receipt(name, scope)
        proof = self.admission.proofs[name]
        self._check_times(receipt)
        paths = _artifact_paths(self.root, receipt)
        required = self._check_capabilities(proof, receipt, paths)
        semantic = self._semantic_result(name, scope, receipt, paths)
        require(
            isinstance(receipt["observations"], list) and receipt["observations"],
            "missing observations",
        )
        observations = []
        ids: set[str] = set()
        for row in receipt["observations"]:
            mapping(row, ("id", "outcome", "assertion_definition", "boundaries", "evidence"))
            assertion = row["id"]
            require(
                assertion in proof["assertions"] and assertion not in ids,
                "unexpected/duplicate assertion",
            )
            ids.add(assertion)
            require(
                row["outcome"] in {"pass", "fail"}
                and matches(FINGERPRINT, row["assertion_definition"]),
                "invalid assertion result",
            )
            boundaries = identifiers(row["boundaries"])
            require(set(boundaries) == set(proof["observes"]), "observation boundary mismatch")
            pointers = identifiers(row["evidence"])
            require(set(pointers) <= paths.keys(), "unknown observation artifact")
            observations.append(
                ObservedAssertion(
                    receipt["proof"],
                    assertion,
                    receipt["definition"],
                    receipt["candidate"],
                    receipt["environment"],
                    receipt["phase"],
                    row["assertion_definition"],
                    receipt["execution"],
                    row["outcome"],
                    boundaries,
                    ", ".join(paths[pointer] for pointer in pointers),
                    tuple(sorted(required)),
                    semantic,
                )
            )
        return observations
