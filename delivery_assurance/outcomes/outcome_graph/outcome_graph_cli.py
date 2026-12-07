"""Owner-local outcome declarations and deterministic evidence bindings.

The caller supplies protected declarations and attested observations. This command never
executes a selector or promotes candidate-owned test output to evidence.
"""

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from delivery_assurance.gating.system.system_service import load_plan
from delivery_assurance.outcomes.contract.contract_domain import (
    Admission,
    admit,
    contract_lock,
    plan_jobs,
)
from delivery_assurance.outcomes.contract.contract_service import (
    load_catalog,
    outcome_changed_paths,
    select_affected,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    require,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_service import (
    read_document,
)
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    compile_outcomes,
    graph_preview,
)
from delivery_assurance.outcomes.outcome_graph.outcome_graph_service import publish_graph
from delivery_assurance.outcomes.outcome_surface.outcome_surface_domain import surface_matrix
from delivery_assurance.platform.documents import INCOMPLETE, GateError
from delivery_assurance.traceability.criterion.criterion_service import Config, scan

PROTECTED_COMMANDS = ("admit", "affected", "publish")
COMMANDS = ("plan", "jobs", "compile", "admit", "lock", "affected", "publish")


def outcomes_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance outcomes", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("command", choices=COMMANDS, help="what to produce from the catalog")
    parser.add_argument("--catalog", type=Path, required=True, help="outcome catalog declaration")
    parser.add_argument("--root", type=Path, required=True, help="candidate repository root")
    parser.add_argument("--decision", default="merge", help="decision phase (default: merge)")
    parser.add_argument("--candidate", help="expected candidate identity for jobs")
    parser.add_argument("--environment", help="expected verification environment for jobs")
    parser.add_argument("--inventory", type=Path, help="protected operation inventory")
    parser.add_argument("--profile", type=Path, help="independently approved profile declaration")
    parser.add_argument("--approved-lock", type=Path, help="approved contract lock")
    parser.add_argument("--findings", type=Path, help="protected open semantic findings")
    parser.add_argument("--system-plan", type=Path, help="protected system plan for affected")
    parser.add_argument("--base", help="committed tree for affected selection")
    parser.add_argument("--revision", help="candidate committed tree for affected selection")
    parser.add_argument("--owner", help="graph owner system for publish")
    parser.add_argument("--workspace", type=Path, help="protected TSF staging workspace")
    parser.add_argument("--policy", type=Path, help="decision policy to extend on publish")
    parser.add_argument("--trudag", default="trudag", help="trusted trudag executable")
    return parser


def _plan(admission: Admission, _: argparse.Namespace) -> Declaration:
    return {
        "status": "static-plan-only",
        "operations": sorted(admission.operations),
        "missing_selectors": admission.missing_selectors,
        "coverage": {
            name: surface_matrix(contract)
            for name, contract in sorted(admission.operations.items())
        },
    }


def _jobs(admission: Admission, args: argparse.Namespace) -> Declaration:
    return plan_jobs(admission, args.decision, args.candidate, args.environment)


def _compile(admission: Admission, args: argparse.Namespace) -> Declaration:
    return {
        "status": "preview-only",
        "leaves": [asdict(leaf) for leaf in compile_outcomes(admission, args.decision)],
        "graph": graph_preview(admission, args.decision),
    }


def _lock(admission: Admission, _: argparse.Namespace) -> Declaration:
    return contract_lock(admission)


def _protected(args: argparse.Namespace) -> tuple[object, object, object]:
    require(
        all((args.inventory, args.approved_lock, args.findings)),
        "protected inventory, approved lock and findings required",
    )
    return (
        read_document(args.inventory),
        read_document(args.approved_lock),
        read_document(args.findings),
    )


def _admit(admission: Admission, args: argparse.Namespace) -> Declaration:
    admission = admit(admission, *_protected(args))
    return {
        "status": "static-admission-only",
        "operations": sorted(admission.operations),
        "semantic_coverage": admission.semantic_coverage,
    }


def _affected(admission: Admission, args: argparse.Namespace) -> Declaration:
    inventory, approved_lock, findings = _protected(args)
    require(
        all((args.system_plan, args.base, args.revision)),
        "protected system plan and committed tree pair required",
    )
    plan = load_plan(args.system_plan)
    changes = outcome_changed_paths(args.root, args.base, args.revision)
    selected, reason = select_affected(
        admission, inventory, approved_lock, findings, plan.systems, plan.global_paths, changes
    )
    return {
        "status": "affected-plan-only",
        "operations": sorted(selected.operations),
        "reason": reason,
    }


def _publish(admission: Admission, args: argparse.Namespace) -> Declaration:
    inventory, approved_lock, findings = _protected(args)
    require(
        all((args.owner, args.workspace, args.policy)),
        "protected graph owner, staging workspace and policy required",
    )
    leaves = publish_graph(
        admission,
        inventory,
        approved_lock,
        findings,
        args.owner,
        args.workspace,
        args.policy,
        args.decision,
        trudag=args.trudag,
    )
    return {"status": "staged-graph-published-not-verified", "leaves": leaves}


_HANDLERS: dict[str, Callable[[Admission, argparse.Namespace], Declaration]] = {
    "plan": _plan,
    "jobs": _jobs,
    "compile": _compile,
    "admit": _admit,
    "lock": _lock,
    "affected": _affected,
    "publish": _publish,
}


def outcome_graph_cli_main(argv: list[str]) -> int:
    args = outcomes_parser().parse_args(argv)
    try:
        report = scan(Config(args.root))
        admission = load_catalog(
            args.catalog,
            args.root,
            report,
            planning=args.command == "plan",
            approved_profile=read_document(args.profile) if args.profile else None,
        )
        result = _HANDLERS[args.command](admission, args)
        print(json.dumps(result, sort_keys=True, indent=2))
    except (GateError, TypeError, ValueError, OSError, RecursionError) as error:
        print(f"outcomes: {error}", file=sys.stderr)
        return INCOMPLETE
    return 0
