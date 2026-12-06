"""Run one test command and write candidate-bound evidence for a non-pytest evaluation."""

import argparse
import sys
from pathlib import Path

from delivery_assurance.evidence.command_run.command_run_service import (
    CommandRun,
    command_launcher,
    produce_command_evidence,
)
from delivery_assurance.platform.arguments import add_limits, nonblank
from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import Deadline

_USAGE = "usage: delivery-assurance evidence run [options] -- COMMAND [ARG ...]"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance evidence run",
        usage=_USAGE.removeprefix("usage: "),
        description=__doc__,
        allow_abbrev=False,
    )
    parser.add_argument("--evaluation", required=True, help="evaluation ID the evidence is for")
    parser.add_argument("--artifact", type=Path, required=True, help="release artifact file")
    parser.add_argument("--candidate", type=nonblank, required=True)
    parser.add_argument("--environment", type=nonblank, required=True)
    parser.add_argument("--output", type=Path, required=True, help="protected evidence directory")
    parser.add_argument("--provenance", type=Path, help="protected source-to-artifact receipt")
    parser.add_argument("--junit", type=Path, help="JUnit XML report the command writes")
    parser.add_argument("--testcase", help="with --junit: the testcase that decides the outcome")
    add_limits(parser, "command run")
    return parser


def command_run_cli_main(argv: list[str]) -> int:
    if argv[:1] in (["-h"], ["--help"]):
        _parser().print_help()
        return 0
    if argv[:1] != ["run"]:
        print(_USAGE, file=sys.stderr)
        return 2
    options, separator, command = (
        (argv[1 : argv.index("--")], "--", argv[argv.index("--") + 1 :])
        if "--" in argv
        else (argv[1:], "", [])
    )
    args = _parser().parse_args(options)
    if not separator or not command:
        print(
            f"delivery-assurance evidence run: give the command after --\n{_USAGE}", file=sys.stderr
        )
        return 2
    try:
        run = CommandRun(
            args.evaluation,
            tuple(command),
            args.artifact.resolve(),
            args.candidate,
            args.environment,
            args.output.resolve(),
            args.timeout,
            Path.cwd(),
            None if args.junit is None else args.junit.resolve(),
            args.testcase,
            args.provenance,
        )
        directory = produce_command_evidence(run, command_launcher(Deadline(args.deadline)))
    except (GateError, OSError) as error:
        print(f"delivery-assurance evidence run: {error}", file=sys.stderr)
        return 2
    print(directory)  # Callers use the fresh run directory.
    return 0
