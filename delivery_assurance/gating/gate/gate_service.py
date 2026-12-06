"""Gate a delivery decision on explicitly required Eclipse TSF evaluations."""

import contextlib
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, cast

from delivery_assurance.evidence.sensitivity.sensitivity_domain import (
    DETECTED,
    ReceiptScope,
    check_sensitivity,
    receipt_file,
    tested_by,
)
from delivery_assurance.evidence.signature.signature_domain import (
    AttestationVerifier,
    StatementSigner,
    signature_problem,
)
from delivery_assurance.gating.attestation.attestation_domain import (
    AttestedEvaluation,
    DecisionRecord,
)
from delivery_assurance.gating.attestation.attestation_service import publish_decision
from delivery_assurance.gating.gate.gateways.trudag_scorer import TruDagScorer
from delivery_assurance.gating.policy.policy_domain import (
    EvaluationRequirement,
    Sensitivity,
    SignerIdentity,
    has_system_assumptions,
    load_runs,
    load_sensitivity,
    load_signing,
    required_evaluations,
    valid_verification,
)
from delivery_assurance.gating.summary.summary_service import (
    EvaluationRecord,
    decision_result,
    records_as_json,
    write_summary,
)
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import LEAF_PREFIX
from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import clause_report_problem
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import (
    CONTRADICTION,
    FINGERPRINT,
    INCOMPLETE,
    STABLE_ID,
    GateError,
    matches,
    parse_json,
    read_json,
)
from delivery_assurance.platform.git import checkout_root
from delivery_assurance.platform.process import Deadline
from delivery_assurance.platform.release import tool_version

GATE = "@gate"
VALIDATOR_ORIGINS = {"Validator", "Validator with References"}
RUN_COUNT = "run_count"
"""Scope field pinned as a minimum when the policy requires repeated runs of an evaluation."""


@dataclass(frozen=True)
class Diagnostic:
    """One actionable gate failure for an evaluation, or for the whole decision (``@gate``)."""

    ident: str
    status: int
    message: str
    log: Path | None = None
    evidence: str | None = None

    def scoped(self, system: str) -> "Diagnostic":
        return Diagnostic(
            f"{system}/{self.ident}", self.status, self.message, self.log, self.evidence
        )


def decision_status(diagnostics: list[Diagnostic]) -> int:
    """Return the decision exit status: a contradiction takes precedence over incompleteness."""
    return min((item.status for item in diagnostics), default=0)


class GraphScorer(Protocol):
    def lint(self, workspace: Path, log: Path) -> None: ...

    def score(self, workspace: Path, log: Path, dump: Path, results: Path) -> None: ...


def trudag_scorer(executable: str, timeout_seconds: int, deadline: Deadline) -> GraphScorer:
    """Return the trusted ``trudag`` executable as the gate's graph scorer."""
    return TruDagScorer(executable, timeout_seconds, deadline)


@dataclass(frozen=True)
class GateRequest:
    workspace: Path
    policy: Path
    decision: str
    candidate: str
    environment: str
    log_dir: Path
    artifact_digest: str | None = None
    runner_digest: str | None = None
    sensitivity_receipts: Path | None = None
    source_root: Path | None = None
    """Checkout that patch faults and generated mutants must match; defaults to the policy's."""


@dataclass(frozen=True)
class GateResult:
    diagnostics: list[Diagnostic]
    run_dir: Path | None
    records: tuple[EvaluationRecord, ...] = ()

    @property
    def status(self) -> int:
        return decision_status(self.diagnostics)


def _index_by_id(records: list[object], label: str) -> defaultdict[str, list[dict[str, object]]]:
    indexed: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
    for record in records:
        ident: object = record.get("id") if isinstance(record, dict) else None
        if not isinstance(record, dict) or not matches(STABLE_ID, ident):
            raise GateError(f"invalid evaluation ID in {label}")
        indexed[cast("str", ident)].append(record)
    return indexed


def load_scores(path: Path) -> defaultdict[str, list[dict[str, object]]]:
    dump = read_json(path, "trudag score dump")
    if not isinstance(dump, dict) or not isinstance(dump.get("scores"), list):
        raise GateError("trudag score dump is missing its scores list")
    return _index_by_id(dump["scores"], "trudag score dump")


def load_results(path: Path) -> defaultdict[str, list[dict[str, object]]]:
    try:
        with path.open(encoding="utf-8") as source:
            records = [parse_json(line) for line in source]
    except FileNotFoundError:
        records = []
    except OSError:
        raise GateError("could not read validator results") from None
    except (ValueError, InvalidOperation, RecursionError):
        raise GateError("invalid JSON line in validator results") from None
    return _index_by_id(records, "validator results")


def _evidence_pointer(results: list[dict[str, object]]) -> str | None:
    if len(results) != 1:
        return None
    pointer = results[0].get("evidence")
    return pointer if isinstance(pointer, str) and pointer.strip() else None


def _cardinality_problems(
    scores: list[dict[str, object]], results: list[dict[str, object]]
) -> list[str]:
    problems = []
    for rows, label in ((results, "validator result"), (scores, "trudag score")):
        if not rows:
            problems.append(f"missing {label}")
        elif len(rows) > 1:
            problems.append(f"duplicate {label}s")
    return problems


def _too_few_runs(result: dict[str, object], scope: dict[str, object]) -> bool:
    """Return whether the scope requires more runs than the result states."""
    if RUN_COUNT not in scope:
        return False
    observed, required = result.get(RUN_COUNT), scope[RUN_COUNT]
    return type(observed) is not int or type(required) is not int or observed < required


def _scope_mismatch(result: dict[str, object], scope: dict[str, object]) -> list[str]:
    exact = {field: value for field, value in scope.items() if field != RUN_COUNT}
    mismatch = [field for field, expected in exact.items() if result.get(field) != expected]
    if _too_few_runs(result, scope):
        mismatch.append(RUN_COUNT)
    if (
        "artifact" in result
        and "artifact" not in scope
        and (
            not matches(FINGERPRINT, result["artifact"]) or result["artifact"] != scope["candidate"]
        )
    ):
        mismatch.append("artifact")
    if "runner_digest" in result and "runner_digest" not in scope:
        mismatch.append("runner_digest")
    if (
        "verification" in scope
        and "verification" not in mismatch
        and not valid_verification(result.get("verification"))
    ):
        mismatch.append("verification")
    return mismatch


def _outcome_problem(result: dict[str, object], evidence: str | None) -> str | None:
    outcome = result.get("outcome")
    if outcome == "skipped":
        return "evaluation skipped, run it for this delivery"
    if outcome == "incomplete":
        detail = result.get("detail")
        message = detail if isinstance(detail, str) and detail else "complete evidence verification"
        return f"evaluation incomplete, {message}"
    if outcome not in ("pass", "fail") or evidence is None:
        return "validator result lacks a verified outcome or evidence pointer"
    return None


def _score_problem(score: dict[str, object], outcome: object) -> str | None:
    origin = score.get("origin")
    value = score.get("score")
    if not isinstance(origin, str) or origin not in VALIDATOR_ORIGINS:
        return "expected a direct validator score, inspect the statement"
    expected = 1 if outcome == "pass" else 0
    if type(value) not in (int, Decimal) or value != expected:
        return f"trudag score disagrees with verified {outcome}, inspect the validator"
    return None


def check_evaluation(
    scores: list[dict[str, object]], results: list[dict[str, object]], scope: dict[str, object]
) -> tuple[int, str, str | None]:
    """Return a status, remediation and evidence pointer for one evaluation."""
    evidence = _evidence_pointer(results)
    problems = _cardinality_problems(scores, results)
    if problems:
        return INCOMPLETE, ", ".join(problems), evidence

    (result,) = results
    mismatch = _scope_mismatch(result, scope)
    if mismatch:
        fields = ", ".join(mismatch)
        return (
            INCOMPLETE,
            f"stale or mismatched evidence scope ({fields}), regenerate evidence",
            evidence,
        )
    problem = _outcome_problem(result, evidence)
    if problem is None:
        (score,) = scores
        problem = _score_problem(score, result.get("outcome"))
    ident = result.get("id")
    if (
        problem is None
        and isinstance(ident, str)
        and ident.startswith(LEAF_PREFIX)
        and evidence is not None
    ):
        problem = clause_report_problem(result, evidence)
    if problem is not None:
        return INCOMPLETE, problem, evidence
    if result.get("outcome") == "fail":
        return CONTRADICTION, "verified evaluation failed, inspect the evidence", evidence
    return 0, "", None


def evidence_scope(
    request: GateRequest, requirement: EvaluationRequirement, runs: int = 1
) -> dict[str, object]:
    scope: dict[str, object] = {
        "candidate": request.candidate,
        "fingerprint": requirement.fingerprint,
        "environment": request.environment,
    }
    if requirement.verification is not None:
        scope["verification"] = requirement.verification
    if request.artifact_digest is not None:
        scope["artifact"] = request.artifact_digest
    if request.runner_digest is not None:
        scope["runner_digest"] = request.runner_digest
    if runs > 1:
        scope[RUN_COUNT] = runs
    return scope


@dataclass(frozen=True)
class TrustChecks:
    """Checks beyond the evidence scope: signed records and proof that the check can fail."""

    sensitivity: dict[str, Sensitivity]
    signer: SignerIdentity | None
    attestations: AttestationVerifier | None
    receipts: Path | None
    policy_dir: Path
    source_root: Path | None = None

    def gaps(
        self,
        ident: str,
        fingerprint: str,
        result: dict[str, object] | None,
        evidence: str | None,
        *,
        passed: bool,
    ) -> tuple[list[str], dict[str, str] | None]:
        """Return blocking problems and, when faults are declared, each fault's status."""
        gaps = []
        if self.signer is not None and passed:
            problem = signature_problem(evidence, self.signer, self.attestations, result)
            if problem is not None:
                gaps.append(f"signature: {problem}")
        declared = self.sensitivity.get(ident)
        if declared is None:
            return gaps, None
        scope = ReceiptScope(
            ident,
            fingerprint,
            tested_by(result),
            self.receipts,
            self.policy_dir,
            self.source_root,
        )
        faults = check_sensitivity(scope, declared)
        if self.signer is not None and self.receipts is not None:
            for fault, status in faults.items():
                if status == DETECTED:
                    receipt = receipt_file(self.receipts, ident, fault)
                    problem = signature_problem(str(receipt), self.signer, self.attestations)
                    if problem is not None:
                        faults[fault] = f"fault {fault} receipt signature: {problem}"
        if declared.required:
            gaps.extend(f"sensitivity: {p}" for p in faults.values() if p != DETECTED)
        return gaps, faults


def verify_gate(
    request: GateRequest,
    scorer: GraphScorer,
    required: dict[str, EvaluationRequirement] | None = None,
    attestations: AttestationVerifier | None = None,
    signer: StatementSigner | None = None,
) -> GateResult:
    """Lint and score the graph, then check every required evaluation's evidence.

    The run directory gets the reviewer summary and the decision statement; with ``signer`` the
    statement is also signed, and a decision that cannot be signed is incomplete.
    """
    log = None
    run_dir = None
    try:
        if required is None:
            required = required_evaluations(request.policy, request.decision)
            if has_system_assumptions(required):
                raise GateError("cross-system assumptions require a systems decision")
        runs = load_runs(request.policy)
        trust = TrustChecks(
            load_sensitivity(request.policy),
            load_signing(request.policy),
            attestations,
            request.sensitivity_receipts,
            request.policy.parent,
            request.source_root or checkout_root(request.policy.parent),
        )
        try:
            request.log_dir.mkdir(parents=True, exist_ok=True)
            run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=request.log_dir.absolute()))
        except OSError:
            raise GateError(f"could not initialize run logs in {str(request.log_dir)!r}") from None
        log = run_dir / "lint.log"
        scorer.lint(request.workspace, log)
        log = run_dir / "score.log"
        dump_path = run_dir / "scores.json"
        results_path = run_dir / "results.jsonl"
        scorer.score(request.workspace, log, dump_path, results_path)
        scores = load_scores(dump_path)
        results = load_results(results_path)
    except GateError as error:
        result = GateResult([Diagnostic(GATE, INCOMPLETE, str(error), log)], run_dir)
        return _summarize(request, result, signer)

    diagnostics = []
    records = []
    for ident, requirement in sorted(required.items()):
        status, message, evidence = check_evaluation(
            scores[ident], results[ident], evidence_scope(request, requirement, runs.get(ident, 1))
        )
        if status:
            if "missing validator result" in message and log is not None:
                message += _validator_hint(log)
            diagnostics.append(Diagnostic(ident, status, message, log, evidence))
        elif len(results[ident]) == 1:
            evidence = cast("str", results[ident][0].get("evidence"))
        single = results[ident][0] if len(results[ident]) == 1 else None
        gaps, faults = trust.gaps(
            ident, requirement.fingerprint, single, evidence, passed=not status
        )
        diagnostics.extend(Diagnostic(ident, INCOMPLETE, gap, log) for gap in gaps)
        if gaps:
            status = status or INCOMPLETE
        report_digest = (
            single.get("evidence_digest") if single and ident.startswith(LEAF_PREFIX) else None
        )
        records.append(
            EvaluationRecord(
                ident,
                decision_result(status),
                evidence,
                requirement.fingerprint,
                message,
                requirement.property_ref,
                requirement.verification,
                faults,
                evidence_digest=report_digest if isinstance(report_digest, str) else None,
            )
        )
    return _summarize(request, GateResult(diagnostics, run_dir, tuple(records)), signer)


LOG_TAIL_BYTES = 64 * 1024


def _validator_hint(log: Path) -> str:
    """Quote the last error line of the scoring log, the usual reason a result is missing."""
    try:
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - LOG_TAIL_BYTES))
            tail = stream.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    errors = [line.strip() for line in tail if "error" in line.lower() and line.strip()]
    return f" (last scoring error: {errors[-1][:300]})" if errors else ""


def gate_summary(request: GateRequest, result: GateResult) -> dict[str, Any]:
    try:
        policy_digest: str | None = file_digest(request.policy)
    except OSError:
        policy_digest = None
    return {
        "tool_version": tool_version(),
        "policy_digest": policy_digest,
        "decision": request.decision,
        "result": decision_result(result.status),
        "candidate": request.candidate,
        "environment": request.environment,
        "policy": str(request.policy),
        "workspace": str(request.workspace),
        "decision_errors": [item.message for item in result.diagnostics if item.ident == GATE],
        "evaluations": records_as_json(list(result.records)),
    }


def _decision_record(summary: dict[str, Any], status: int) -> DecisionRecord:
    """Return what a gate summary attests: the decision, its scope and each evaluation."""
    return DecisionRecord(
        decision=summary["decision"],
        candidate=summary["candidate"],
        exit_status=status,
        tool_version=summary["tool_version"],
        policy_digest=summary["policy_digest"],
        environment=summary["environment"],
        evaluations=tuple(
            AttestedEvaluation(
                item["id"], item["result"], item["fingerprint"], item.get("evidence_digest")
            )
            for item in summary["evaluations"]
        ),
    )


def _summarize(
    request: GateRequest, result: GateResult, signer: StatementSigner | None
) -> GateResult:
    """Write the summary and decision statement; only a requested signature can block."""
    if result.run_dir is None:
        return result
    summary = gate_summary(request, result)
    with contextlib.suppress(OSError):
        write_summary(result.run_dir, summary)
    problem = publish_decision(result.run_dir, _decision_record(summary, result.status), signer)
    if problem is None:
        return result
    return GateResult(
        [*result.diagnostics, Diagnostic(GATE, INCOMPLETE, problem)],
        result.run_dir,
        result.records,
    )
