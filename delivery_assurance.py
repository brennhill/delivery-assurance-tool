"""Gate a delivery decision on explicitly required Eclipse TSF evaluations."""

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Never, cast

STABLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
FINGERPRINT = re.compile(r"sha256:[0-9a-f]{64}")
RESULTS_FILE = "DELIVERY_ASSURANCE_RESULTS_FILE"
VALIDATOR_ORIGINS = {"Validator", "Validator with References"}
GATE = "@gate"
INCOMPLETE = 2
CONTRADICTION = 1
MAX_TIMEOUT_SECONDS = 86400
OBLIGATION_POLICY_VERSION = 2
SYSTEM_ASSUMPTION_PREFIX = "system:"


class GateError(ValueError):
    """An input or tool failure makes the decision incomplete."""


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON object key")
        obj[key] = value
    return obj


def invalid_number(_: str) -> Never:
    raise ValueError("non-finite number")


def parse_json(text: str) -> Any:
    return json.loads(
        text,
        object_pairs_hook=unique_object,
        parse_float=Decimal,
        parse_constant=invalid_number,
    )


def read_json(path: Path, label: str, *, max_bytes: int | None = None) -> Any:
    try:
        with path.open("rb") as stream:
            data = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
    except OSError:
        raise GateError(f"could not read {label} {str(path)!r}") from None
    if max_bytes is not None and len(data) > max_bytes:
        raise GateError(f"{label} {str(path)!r} exceeds {max_bytes} bytes")
    try:
        return parse_json(data.decode("utf-8"))
    except (ValueError, InvalidOperation, RecursionError):
        raise GateError(f"invalid JSON in {label} {str(path)!r}") from None


def publish_text(path: Path, content: str) -> None:
    """Replace a text file after its complete contents have been written."""
    stream = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed below before publication.
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    )
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def nonblank_strings(values: object) -> bool:
    return isinstance(values, list) and all(
        isinstance(value, str) and value.strip() for value in values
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
    fields = {"property", "assumptions", "subject", "verifier", "configuration", "evaluation"}
    if not isinstance(definition, dict) or definition.keys() - {"verification"} != fields:
        raise GateError(
            f"invalid verification obligation {ident!r}, expected {', '.join(sorted(fields))}"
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


def run_trudag(
    command: list[str], workspace: Path, log: Path, timeout: int, results_path: Path | None = None
) -> None:
    environment = os.environ.copy()
    environment.pop(RESULTS_FILE, None)
    if results_path is not None:
        environment[RESULTS_FILE] = str(results_path)
    name = " ".join(command[1:3] if command[1] == "manage" else command[1:2])
    try:
        with (
            log.open("wb") as output,
            # The command starts with the trusted, resolved TruDAG executable.
            subprocess.Popen(  # noqa: S603
                command,
                cwd=workspace,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == "posix",
            ) as process,
        ):
            try:
                status = process.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                stop_process(process)
                raise
    except subprocess.TimeoutExpired:
        raise GateError(f"trudag {name} exceeded {timeout}s") from None
    except KeyboardInterrupt:
        raise GateError(f"trudag {name} was interrupted") from None
    except OSError:
        raise GateError(f"could not run trudag {name} in {str(workspace)!r}") from None
    if status:
        raise GateError(f"trudag {name} exited {status}, inspect the tool log")


def stop_process(process: subprocess.Popen[bytes]) -> None:
    """Stop a subprocess started in its own session on POSIX."""
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    else:
        process.kill()


def index_by_id(records: list[object], label: str) -> defaultdict[str, list[dict[str, object]]]:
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
    return index_by_id(dump["scores"], "trudag score dump")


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
    return index_by_id(records, "validator results")


def check_evaluation(  # noqa: C901, PLR0911, PLR0912
    scores: list[dict[str, object]], results: list[dict[str, object]], scope: dict[str, object]
) -> tuple[int, str, str | None]:
    """Return a status, remediation and evidence pointer for one evaluation."""
    evidence = None
    if len(results) == 1:
        pointer = results[0].get("evidence")
        if isinstance(pointer, str) and pointer.strip():
            evidence = pointer
    problems = []
    for rows, label in ((results, "validator result"), (scores, "trudag score")):
        if not rows:
            problems.append(f"missing {label}")
        elif len(rows) > 1:
            problems.append(f"duplicate {label}s")
    if problems:
        return INCOMPLETE, ", ".join(problems), evidence

    (result,) = results
    mismatch = [
        field
        for field, expected in scope.items()
        if (field not in {"runner_digest", "artifact"} or field in result)
        and result.get(field) != expected
    ]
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
    if mismatch:
        fields = ", ".join(mismatch)
        return (
            INCOMPLETE,
            f"stale or mismatched evidence scope ({fields}), regenerate evidence",
            evidence,
        )
    outcome = result.get("outcome")
    if outcome == "skipped":
        return INCOMPLETE, "evaluation skipped, run it for this delivery", evidence
    if outcome == "incomplete":
        detail = result.get("detail")
        message = detail if isinstance(detail, str) and detail else "complete evidence verification"
        return INCOMPLETE, f"evaluation incomplete, {message}", evidence
    if outcome not in ("pass", "fail") or evidence is None:
        return INCOMPLETE, "validator result lacks a verified outcome or evidence pointer", evidence

    (score,) = scores
    origin = score.get("origin")
    value = score.get("score")
    if not isinstance(origin, str) or origin not in VALIDATOR_ORIGINS:
        return INCOMPLETE, "expected a direct validator score, inspect the statement", evidence
    expected = 1 if outcome == "pass" else 0
    if type(value) not in (int, Decimal) or value != expected:
        return (
            INCOMPLETE,
            f"trudag score disagrees with verified {outcome}, inspect the validator",
            evidence,
        )
    if outcome == "fail":
        return CONTRADICTION, "verified evaluation failed, inspect the evidence", evidence
    return 0, "", None


def report(
    ident: str, status: int, message: str, log: Path | None = None, evidence: str | None = None
) -> None:
    kind = "contradiction" if status == CONTRADICTION else "incomplete"
    pointers = []
    if evidence is not None:
        pointers.append(f"evidence {json.dumps(evidence)}")
    if log is not None:
        pointers.append(f"log {json.dumps(str(log))}")
    suffix = f" ({', '.join(pointers)})" if pointers else ""
    message = message.replace("\r", r"\r").replace("\n", r"\n")
    print(f"{ident} {kind} - {message}{suffix}", file=sys.stderr)


class GateParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        report(GATE, INCOMPLETE, message)
        raise SystemExit(INCOMPLETE)


def positive_int(value: str) -> int:
    number = int(value)
    if not 1 <= number <= MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError("expected seconds from 1 through 86400")
    return number


def nonblank(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("expected a nonblank value")
    return value


def sha256_digest(value: str) -> str:
    if not matches(FINGERPRINT, value):
        raise argparse.ArgumentTypeError("expected a SHA-256 digest")
    return value


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "systems":
        from delivery_assurance_systems import main as systems_main  # noqa: PLC0415

        return systems_main(argv[1:])
    if argv and argv[0] == "criteria":
        from delivery_assurance_criteria import main as criteria_main  # noqa: PLC0415

        return criteria_main(argv[1:])
    if argv and argv[0] == "pytest-evidence":
        from delivery_assurance_pytest import main as pytest_main  # noqa: PLC0415

        return pytest_main(argv[1:])
    parser = GateParser(
        description=__doc__,
        allow_abbrev=False,
        epilog="Use 'delivery-assurance systems --help' to verify independent application graphs and "
        "'delivery-assurance criteria --help' to link requirement criteria to tests.",
    )
    parser.add_argument("--workspace", required=True, type=Path, help="trusted TSF Git checkout")
    parser.add_argument("--policy", required=True, type=Path, help="trusted versioned policy JSON")
    parser.add_argument(
        "--decision", required=True, type=nonblank, help="policy decision to evaluate"
    )
    parser.add_argument(
        "--candidate", required=True, type=nonblank, help="expected immutable candidate identity"
    )
    parser.add_argument("--artifact-digest", type=sha256_digest, help="expected release artifact")
    parser.add_argument("--runner-digest", type=sha256_digest, help="expected runner spec digest")
    parser.add_argument(
        "--environment",
        required=True,
        type=nonblank,
        help="expected verification environment identity",
    )
    parser.add_argument(
        "--log-dir", required=True, type=Path, help="parent directory for per-run logs"
    )
    parser.add_argument(
        "--trudag", default="trudag", help="trusted trudag executable (default: trudag on PATH)"
    )
    parser.add_argument(
        "--timeout",
        default=300,
        type=positive_int,
        help="seconds per trudag command (default: 300)",
    )
    return verify(parser.parse_args(argv))


def evidence_scope(
    args: argparse.Namespace, requirement: EvaluationRequirement
) -> dict[str, object]:
    scope: dict[str, object] = {
        "candidate": args.candidate,
        "fingerprint": requirement.fingerprint,
        "environment": args.environment,
    }
    if requirement.verification is not None:
        scope["verification"] = requirement.verification
    if args.artifact_digest is not None:
        scope["artifact"] = args.artifact_digest
    if args.runner_digest is not None:
        scope["runner_digest"] = args.runner_digest
    return scope


def verify(
    args: argparse.Namespace,
    system: str | None = None,
    *,
    required: dict[str, EvaluationRequirement] | None = None,
) -> int:
    def diagnostic(
        ident: str, status: int, message: str, log: Path | None = None, evidence: str | None = None
    ) -> None:
        report(f"{system}/{ident}" if system else ident, status, message, log, evidence)

    log = None
    try:
        if required is None:
            required = required_evaluations(args.policy, args.decision)
            if any(
                assumption.startswith(SYSTEM_ASSUMPTION_PREFIX)
                for item in required.values()
                for assumption in item.assumptions
            ):
                raise GateError("cross-system assumptions require a systems decision")
        executable = shutil.which(args.trudag)
        if executable is None:
            raise GateError(f"could not find executable {args.trudag!r}")
        executable = str(Path(executable).absolute())
        args.log_dir.mkdir(parents=True, exist_ok=True)
        logs = Path(tempfile.mkdtemp(prefix="run-", dir=args.log_dir.absolute()))
        log = logs / "lint.log"
        run_trudag(
            [executable, "manage", "lint", "--fail-on-error"], args.workspace, log, args.timeout
        )
        log = logs / "score.log"
        dump_path = logs / "scores.json"
        results_path = logs / "results.jsonl"
        run_trudag(
            [executable, "score", "--validate", "--dump", str(dump_path)],
            args.workspace,
            log,
            args.timeout,
            results_path=results_path,
        )
        scores = load_scores(dump_path)
        results = load_results(results_path)
    except GateError as error:
        diagnostic(GATE, INCOMPLETE, str(error), log)
        return INCOMPLETE
    except OSError:
        diagnostic(GATE, INCOMPLETE, f"could not initialize run logs in {str(args.log_dir)!r}")
        return INCOMPLETE

    failures = set()
    for ident, requirement in sorted(required.items()):
        scope = evidence_scope(args, requirement)
        status, message, evidence = check_evaluation(scores[ident], results[ident], scope)
        if status:
            diagnostic(ident, status, message, log, evidence)
            failures.add(status)
    return min(failures, default=0)


if __name__ == "__main__":
    sys.exit(main())
