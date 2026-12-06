"""Check and publish generated outcome leaves in a protected TSF staging workspace."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from delivery_assurance.outcomes.contract.contract_domain import (
    Admission,
    ExtensionValidator,
    admit,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    require,
    versioned,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_service import (
    read_document,
)
from delivery_assurance.outcomes.outcome_graph.gateways.trudag_manage import TruDagManage
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    LEAF_PREFIX,
    OUTCOME_ITEM_MARKER,
    compile_outcomes,
    owner_preview,
    policy_delta,
)
from delivery_assurance.platform.documents import publish_text

DEFAULT_PUBLICATION_TIMEOUT_SECONDS = 60


class ManageCommand(Protocol):
    def run(self, *args: str) -> str:
        """Run ``trudag manage <args>`` in the staging workspace and return its output."""
        ...


def trudag_manage(executable: str, workspace: Path, timeout_seconds: int) -> ManageCommand:
    return TruDagManage(executable, workspace, timeout_seconds)


def check_graph(
    admission: Admission, owner: str, workspace: Path, policy: object, decision: str
) -> tuple[str, ...]:
    """Fail closed when the protected workspace and decision differ from the compiler."""
    desired = owner_preview(admission, owner, decision)
    current = versioned(policy, ("decisions",))
    entries = current["decisions"].get(decision, {})
    actual = {key: value for key, value in entries.items() if key.startswith(LEAF_PREFIX)}
    require(
        actual == {key: value["fingerprint"] for key, value in desired.items()},
        "stale/missing/extra outcome policy entries",
    )
    phase_line = f"        decision: {json.dumps(decision)}"
    for path in workspace.glob(f"{LEAF_PREFIX}*.md"):
        if path.stem in desired:
            continue
        text = path.read_text(encoding="utf-8")
        require(OUTCOME_ITEM_MARKER in text, f"{path.name}: reserved outcome item prefix")
        if phase_line in text.splitlines():
            require(path.stem in desired, f"{path.name}: stale outcome graph item")
    for key, value in desired.items():
        path = workspace / f"{key}.md"
        require(
            path.is_file() and path.read_text(encoding="utf-8") == value["item"],
            f"{key}: stale/missing generated TSF item",
        )
        for claim in value["parents"]:
            require(
                (workspace / f"{claim}.md").is_file(),
                f"{key}: missing local criterion parent {claim}",
            )
    return tuple(sorted(desired))


def _preflight(workspace: Path, desired: dict[str, Declaration]) -> None:
    """Check every input before any write; existing items must already match exactly."""
    for key, item in desired.items():
        path = workspace / f"{key}.md"
        if path.exists():
            require(
                path.is_file() and path.read_text(encoding="utf-8") == item["item"],
                f"{key}: existing graph item differs; use reviewed graph replacement",
            )
        for parent in item["parents"]:
            require(
                (workspace / f"{parent}.md").is_file(), f"{key}: missing local criterion {parent}"
            )


def _reconcile(workspace: Path, desired: dict[str, Declaration], manage: ManageCommand) -> None:
    """Add new generated items and their links; retirement and edits stay protected reviews."""
    for key, item in desired.items():
        path = workspace / f"{key}.md"
        if not path.exists():
            with path.open("x", encoding="utf-8") as output:
                output.write(item["item"])
            manage.run("add-item", path.name)
            manage.run("set-item", key)
        else:
            # Ensure file alone has not been substituted for a registered item.
            manage.run("show-item", key)
        for parent in item["parents"]:
            status = manage.run("show-link", parent, key)
            if status.endswith("=> UNLINKED"):
                manage.run("create-link", parent, key)
                status = manage.run("show-link", parent, key)
            require(status.endswith("=> LINKED"), f"{parent}/{key}: link not reviewed")


def publish_graph(  # noqa: PLR0913, PLR0917 — the documented controller interface.
    admission: Admission,
    inventory: object,
    approved_lock: object,
    findings: object,
    owner: str,
    workspace: Path,
    policy_path: Path,
    decision: str,
    *,
    trudag: str = "trudag",
    timeout: int = DEFAULT_PUBLICATION_TIMEOUT_SECONDS,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> tuple[str, ...]:
    """Reconcile a protected staging workspace using native TruDag commands.

    The controller must supply a reviewed snapshot and a staging worktree; this
    does not commit, push, approve changed policy fingerprints or retire leaves.
    A failed command leaves the staging worktree unqualified for inspection.
    """
    admission = admit(
        admission, inventory, approved_lock, findings, extension_validators=extension_validators
    )
    require(type(timeout) is int and timeout > 0, "invalid publication timeout")
    require(workspace.is_dir(), "missing protected graph workspace")
    original = read_document(policy_path)
    leaves = tuple(leaf for leaf in compile_outcomes(admission, decision) if leaf.owner == owner)
    require(bool(leaves), f"no outcome leaves for owner {owner}")
    desired = owner_preview(admission, owner, decision)
    policy = policy_delta(original, leaves, decision)
    _preflight(workspace, desired)
    manage = trudag_manage(trudag, workspace, timeout)
    _reconcile(workspace, desired, manage)
    manage.run("lint", "--fail-on-error")
    check_graph(admission, owner, workspace, policy, decision)
    # Policy is published only after successful native graph reconciliation.
    if policy != original:
        publish_text(policy_path, json.dumps(policy, sort_keys=True, indent=2) + "\n")
    return tuple(sorted(desired))
