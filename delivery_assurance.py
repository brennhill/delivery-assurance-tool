"""Gate a delivery decision on explicitly required Eclipse TSF evaluations."""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

STABLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
FINGERPRINT = re.compile(r"sha256:[0-9a-f]{64}")
RESULTS_FILE = "DELIVERY_ASSURANCE_RESULTS_FILE"
VALIDATOR_ORIGINS = {"Validator", "Validator with References"}
GATE = "@gate"
INCOMPLETE = 2
CONTRADICTION = 1


class GateError(ValueError):
    """An input or tool failure makes the decision incomplete."""


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON object key")
        obj[key] = value
    return obj


def invalid_number(_):
    raise ValueError("non-finite number")


def parse_json(text):
    return json.loads(
        text,
        object_pairs_hook=unique_object,
        parse_float=Decimal,
        parse_constant=invalid_number,
    )


def read_json(path, label):
    try:
        return parse_json(path.read_text(encoding="utf-8"))
    except OSError:
        raise GateError(f"could not read {label} {str(path)!r}") from None
    except (ValueError, InvalidOperation, RecursionError):
        raise GateError(f"invalid JSON in {label} {str(path)!r}") from None


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def required_evaluations(path, decision):
    policy = read_json(path, "policy")
    version = policy.get("version") if isinstance(policy, dict) else None
    if type(version) is not int or version != 1:
        raise GateError("use a policy with integer version 1")
    decisions = policy.get("decisions")
    required = decisions.get(decision) if isinstance(decisions, dict) else None
    if not isinstance(required, dict) or not required:
        raise GateError(f"declare required evaluation IDs for decision {decision!r}")
    for ident, fingerprint in required.items():
        if not matches(STABLE_ID, ident) or not matches(FINGERPRINT, fingerprint):
            raise GateError(f"declare a stable evaluation ID and a SHA-256 fingerprint for {ident!r}")
    return required


def run_trudag(command, workspace, log, timeout, results_path=None):
    environment = os.environ.copy()
    environment.pop(RESULTS_FILE, None)
    if results_path is not None:
        environment[RESULTS_FILE] = str(results_path)
    name = " ".join(command[1:3] if command[1] == "manage" else command[1:2])
    try:
        with log.open("wb") as output:
            with subprocess.Popen(
                command,
                cwd=workspace,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == "posix",
            ) as process:
                try:
                    status = process.wait(timeout=timeout)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    if os.name == "posix":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    raise
    except subprocess.TimeoutExpired:
        raise GateError(f"trudag {name} exceeded {timeout}s") from None
    except KeyboardInterrupt:
        raise GateError(f"trudag {name} was interrupted") from None
    except OSError:
        raise GateError(f"could not run trudag {name} in {str(workspace)!r}") from None
    if status:
        raise GateError(f"trudag {name} exited {status}, inspect the tool log")


def index_by_id(records, label):
    indexed = defaultdict(list)
    for record in records:
        ident = record.get("id") if isinstance(record, dict) else None
        if not matches(STABLE_ID, ident):
            raise GateError(f"invalid evaluation ID in {label}")
        indexed[ident].append(record)
    return indexed


def load_scores(path):
    dump = read_json(path, "trudag score dump")
    if not isinstance(dump, dict) or not isinstance(dump.get("scores"), list):
        raise GateError("trudag score dump is missing its scores list")
    return index_by_id(dump["scores"], "trudag score dump")


def load_results(path):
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


def check_evaluation(scores, results, scope):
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

    result, = results
    mismatch = [
        field for field, expected in scope.items()
        if result.get(field) != expected
    ]
    if mismatch:
        fields = ", ".join(mismatch)
        return INCOMPLETE, f"stale or mismatched evidence scope ({fields}), regenerate evidence", evidence
    outcome = result.get("outcome")
    if outcome == "skipped":
        return INCOMPLETE, "evaluation skipped, run it for this delivery", evidence
    if outcome == "incomplete":
        return INCOMPLETE, "evaluation incomplete, complete evidence verification", evidence
    if outcome not in ("pass", "fail") or evidence is None:
        return INCOMPLETE, "validator result lacks a verified outcome or evidence pointer", evidence

    score, = scores
    origin = score.get("origin")
    value = score.get("score")
    if not isinstance(origin, str) or origin not in VALIDATOR_ORIGINS:
        return INCOMPLETE, "expected a direct validator score, inspect the statement", evidence
    expected = 1 if outcome == "pass" else 0
    if type(value) not in (int, Decimal) or value != expected:
        return INCOMPLETE, f"trudag score disagrees with verified {outcome}, inspect the validator", evidence
    if outcome == "fail":
        return CONTRADICTION, "verified evaluation failed, inspect the evidence", evidence
    return 0, "", None


def report(ident, status, message, log=None, evidence=None):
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
    def error(self, message):
        report(GATE, INCOMPLETE, message)
        raise SystemExit(INCOMPLETE)


def positive_int(value):
    number = int(value)
    if not 1 <= number <= 86400:
        raise argparse.ArgumentTypeError("expected seconds from 1 through 86400")
    return number


def nonblank(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("expected a nonblank value")
    return value


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "tlc":
        from delivery_assurance_tlc import main as tlc_main

        return tlc_main(argv[1:])
    if argv and argv[0] == "outcomes":
        from delivery_assurance_outcomes import main as outcomes_main

        return outcomes_main(argv[1:])
    if argv and argv[0] == "systems":
        from delivery_assurance_systems import main as systems_main

        return systems_main(argv[1:])
    if argv and argv[0] == "criteria":
        from delivery_assurance_criteria import main as criteria_main

        return criteria_main(argv[1:])
    parser = GateParser(
        description=__doc__, allow_abbrev=False,
        epilog="Use 'delivery-assurance systems --help' to verify independent application graphs and "
        "'delivery-assurance criteria --help' to link requirement criteria to tests.",
    )
    parser.add_argument("--workspace", required=True, type=Path, help="trusted TSF Git checkout")
    parser.add_argument("--policy", required=True, type=Path, help="trusted versioned policy JSON")
    parser.add_argument("--decision", required=True, type=nonblank, help="policy decision to evaluate")
    parser.add_argument("--candidate", required=True, type=nonblank, help="expected immutable candidate identity")
    parser.add_argument("--environment", required=True, type=nonblank, help="expected verification environment identity")
    parser.add_argument("--log-dir", required=True, type=Path, help="parent directory for per-run logs")
    parser.add_argument("--trudag", default="trudag", help="trusted trudag executable (default: trudag on PATH)")
    parser.add_argument("--timeout", default=300, type=positive_int, help="seconds per trudag command (default: 300)")
    return verify(parser.parse_args(argv))


def verify(args, system=None):
    def diagnostic(ident, status, message, log=None, evidence=None):
        report(f"{system}/{ident}" if system else ident, status, message, log, evidence)

    log = None
    try:
        required = required_evaluations(args.policy, args.decision)
        executable = shutil.which(args.trudag)
        if executable is None:
            raise GateError(f"could not find executable {args.trudag!r}")
        executable = os.path.abspath(executable)
        args.log_dir.mkdir(parents=True, exist_ok=True)
        logs = Path(tempfile.mkdtemp(prefix="run-", dir=args.log_dir.absolute()))
        log = logs / "lint.log"
        run_trudag([executable, "manage", "lint", "--fail-on-error"], args.workspace, log, args.timeout)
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
    for ident, fingerprint in sorted(required.items()):
        scope = {
            "candidate": args.candidate,
            "fingerprint": fingerprint,
            "environment": args.environment,
        }
        status, message, evidence = check_evaluation(scores[ident], results[ident], scope)
        if status:
            diagnostic(ident, status, message, log, evidence)
            failures.add(status)
    return min(failures, default=0)


if __name__ == "__main__":
    sys.exit(main())
