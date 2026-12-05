"""Write the starting files of a first gated guarantee, validated by the loaders that read them."""

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.evidence.fingerprint.fingerprint_service import (
    check_fingerprints,
    load_inputs,
)
from delivery_assurance.gating.system.system_service import load_plan
from delivery_assurance.onboarding.scaffold.scaffold_domain import (
    CRITERIA_FILE,
    INPUTS_FILE,
    PLAN_FILE,
    POLICY_FILE,
    RUNNER_FILE,
    WORKSPACE_DIR,
    NextStepPaths,
    inputs_manifest,
    next_steps,
    render_document,
    starting_policy,
    system_plan,
)
from delivery_assurance.platform.documents import GateError, publish_text
from delivery_assurance.traceability.criterion.criterion_service import (
    DEFAULT_DOCS,
    DEFAULT_EVIDENCE,
    DEFAULT_EXCLUDE,
    DEFAULT_ID_PATTERN,
    DEFAULT_LOCK,
    DEFAULT_PENDING_MAX_DAYS,
    DEFAULT_SECTION,
    DEFAULT_TESTS,
    ConfigurationError,
    criteria_config,
)
from delivery_assurance.traceability.graph.graph_service import load_generation_policy


@dataclass(frozen=True)
class ScaffoldRequest:
    root: Path
    """The repository, as the caller spelled it."""
    directory: Path
    """The scaffold directory, relative to ``root``."""
    decision: str
    system: str | None = None
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScaffoldResult:
    created: tuple[Path, ...]
    next_steps: tuple[str, ...]


def _criteria_settings() -> dict[str, object]:
    return {
        "docs": list(DEFAULT_DOCS),
        "exclude": list(DEFAULT_EXCLUDE),
        "tests": list(DEFAULT_TESTS),
        "section": DEFAULT_SECTION,
        "id_pattern": DEFAULT_ID_PATTERN,
        "lock": DEFAULT_LOCK,
        "evidence": DEFAULT_EVIDENCE,
        "pending_max_days": DEFAULT_PENDING_MAX_DAYS,
    }


def _documents(request: ScaffoldRequest, destination: Path) -> dict[str, str]:
    root_from_directory = os.path.relpath(request.root.resolve(), destination.resolve())
    documents = {
        POLICY_FILE: render_document(starting_policy(request.decision)),
        INPUTS_FILE: render_document(inputs_manifest(Path(root_from_directory).as_posix())),
        CRITERIA_FILE: render_document(_criteria_settings()),
    }
    if request.system is not None:
        documents[PLAN_FILE] = render_document(
            system_plan(request.system, request.paths, request.decision)
        )
    return documents


def _validate(request: ScaffoldRequest, documents: dict[str, str]) -> None:
    """Load every document through the loader that will read it, from a staging directory."""
    with tempfile.TemporaryDirectory(prefix="delivery-assurance-init-") as staging:
        staged = Path(staging)
        for name, text in documents.items():
            (staged / name).write_text(text, encoding="utf-8")
        try:
            load_generation_policy(staged / POLICY_FILE)
            criteria_config(request.root, staged / CRITERIA_FILE)
        except ConfigurationError as error:
            raise GateError(str(error)) from error
        check_fingerprints(staged / POLICY_FILE, load_inputs(staged / INPUTS_FILE))
        if PLAN_FILE in documents:
            load_plan(staged / PLAN_FILE)


def _next_steps(request: ScaffoldRequest, destination: Path) -> list[str]:
    plan = str(destination / PLAN_FILE) if request.system is not None else None
    return next_steps(
        NextStepPaths(
            root=str(request.root),
            config=str(request.directory / CRITERIA_FILE),
            workspace=str(destination / WORKSPACE_DIR),
            policy=str(destination / POLICY_FILE),
            inputs=str(destination / INPUTS_FILE),
            runner=str(destination / RUNNER_FILE),
            decision=request.decision,
            plan=plan,
            system=request.system,
        )
    )


def _refuse_existing(paths: list[Path]) -> None:
    for path in paths:
        if path.exists() or path.is_symlink():
            raise GateError(f"{path} already exists; refusing to overwrite it")


def scaffold(request: ScaffoldRequest) -> ScaffoldResult:
    """Write the policy, inputs manifest, criteria settings and optional system plan.

    Nothing is written when any destination exists or any document fails its loader.
    """
    destination = request.root / request.directory
    documents = _documents(request, destination)
    targets = [destination / name for name in documents]
    _refuse_existing(targets)
    _validate(request, documents)
    destination.mkdir(parents=True, exist_ok=True)
    for target in targets:
        _refuse_existing([target])
        publish_text(target, documents[target.name])
    return ScaffoldResult(tuple(targets), tuple(_next_steps(request, destination)))
