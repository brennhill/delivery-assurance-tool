"""Where each clause of an operation contract is observed, and under which conditions.

A version 2 contract declares all four observation surfaces, every standard condition and the
relations between surfaces. Each one is either covered by clauses or excluded by an approved
``none``; silence is never read as ``none``. Each clause names exactly one surface or one
relation and the conditions it holds under.
"""

from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    ident,
    identifiers,
    mapping,
    named,
    prose,
    require,
)
from delivery_assurance.platform.documents import GateError

SURFACES = ("visual", "behavior", "data", "side_effects")
"""Observation surfaces: rendered UI, interface responses, durable state, outbound effects."""
STANDARD_CONDITIONS = (
    "normal",
    "concurrent",
    "retry",
    "partial_failure",
    "dependency_failure",
    "unauthorized",
    "limits",
)
"""Conditions every contract addresses; a contract may declare further named conditions."""
SURFACE_FIELDS = ("surfaces", "conditions", "relations")
CLAUSE_SURFACE_KEYS = ("surface", "relation", "conditions")


def _excluded(value: Declaration, where: str) -> bool:
    """Return whether ``value`` is an approved ``none``; validate its reason and approval."""
    if "none" not in value:
        return False
    row = value["none"]
    require(
        isinstance(row, dict)
        and set(row) == {"reason", "approval"}
        and all(isinstance(text, str) and text.strip() for text in row.values()),
        f"{where}: none needs a reason and an approval",
    )
    return True


def _surfaces(raw: object) -> dict[str, bool]:
    if not isinstance(raw, dict):
        raise GateError("surfaces: expected an object")
    missing = [name for name in SURFACES if name not in raw]
    require(not missing, f"surfaces: missing {missing}; declare observed_at or none for each")
    rows = mapping(raw, SURFACES)
    active = {}
    for name in SURFACES:
        row = mapping(rows[name], (), ("observed_at", "none"))
        require(
            ("observed_at" in row) != ("none" in row),
            f"surface {name}: declare observed_at or none",
        )
        active[name] = not _excluded(row, f"surface {name}")
        if active[name]:
            prose(row["observed_at"])
    return active


def _conditions(raw: object) -> dict[str, bool]:
    rows = named(raw)
    missing = [name for name in STANDARD_CONDITIONS if name not in rows]
    require(not missing, f"conditions: missing standard condition(s) {missing}")
    active = {}
    for name, value in rows.items():
        row = mapping(value, (), ("description", "none"))
        require(
            name in STANDARD_CONDITIONS or "description" in row,
            f"condition {name}: an added condition needs a description",
        )
        if "description" in row:
            prose(row["description"])
        active[name] = not _excluded(row, f"condition {name}")
    return active


def _relations(raw: object, surfaces: dict[str, bool]) -> set[str]:
    if isinstance(raw, dict):
        require(set(raw) == {"none"}, "relations: expected a list or none")
        _excluded(raw, "relations")
        return set()
    if not isinstance(raw, list) or not raw:
        raise GateError("relations: expected a nonempty list or none")
    relations: set[str] = set()
    for value in raw:
        row = mapping(value, ("id", "between"))
        key = ident(row["id"])
        require(key not in relations, f"relation {key}: duplicate")
        between = row["between"]
        require(
            isinstance(between, list) and len(between) == len(set(between)) == 2,  # noqa: PLR2004
            f"relation {key}: between names two different surfaces",
        )
        for surface in between:
            require(surface in SURFACES, f"relation {key}: unknown surface {surface!r}")
            require(surfaces[surface], f"relation {key}: surface {surface} is declared none")
        relations.add(key)
    return relations


def _clause_target(clause: Declaration, surfaces: dict[str, bool], relations: set[str]) -> str:
    key = clause["id"]
    require(
        ("surface" in clause) != ("relation" in clause),
        f"{key}: name exactly one surface or one relation",
    )
    if "relation" in clause:
        relation = ident(clause["relation"])
        require(relation in relations, f"{key}: unknown relation {relation!r}")
        return "relation:" + relation
    surface = ident(clause["surface"])
    require(surface in SURFACES, f"{key}: unknown surface {surface!r}")
    require(surfaces[surface], f"{key}: surface {surface} is declared none")
    return surface


def surface_definition(contract: Declaration, clauses: dict[str, Declaration]) -> Declaration:
    """Validate surfaces, conditions and relations, and that clauses cover every active one."""
    surfaces = _surfaces(contract["surfaces"])
    conditions = _conditions(contract["conditions"])
    relations = _relations(contract["relations"], surfaces)
    covered: set[str] = set()
    for key, clause in clauses.items():
        covered.add(_clause_target(clause, surfaces, relations))
        for condition in identifiers(clause["conditions"]):
            require(condition in conditions, f"{key}: unknown condition {condition!r}")
            require(conditions[condition], f"{key}: condition {condition} is declared none")
            covered.add("condition:" + condition)
    operation = contract["operation"]
    for name, active in surfaces.items():
        require(not active or name in covered, f"{operation}: surface {name} has no clause")
    for name, active in conditions.items():
        require(
            not active or "condition:" + name in covered,
            f"{operation}: condition {name} has no clause",
        )
    for name in relations:
        require("relation:" + name in covered, f"{operation}: relation {name} has no clause")
    return {key: contract[key] for key in SURFACE_FIELDS}


def surface_matrix(contract: Declaration) -> Declaration:
    """Map each surface, condition and relation to its covering clauses or its approved none."""
    clauses: list[Declaration] = contract["clauses"]

    def entry(value: Declaration, ids: list[str]) -> Declaration:
        return {"none": value["none"]} if "none" in value else {"clauses": sorted(ids)}

    relations = contract["relations"]
    return {
        "surfaces": {
            name: entry(value, [c["id"] for c in clauses if c.get("surface") == name])
            for name, value in contract["surfaces"].items()
        },
        "conditions": {
            name: entry(value, [c["id"] for c in clauses if name in c["conditions"]])
            for name, value in contract["conditions"].items()
        },
        "relations": (
            {"none": relations["none"]}
            if isinstance(relations, dict)
            else {
                row["id"]: {
                    "between": row["between"],
                    "clauses": sorted(c["id"] for c in clauses if c.get("relation") == row["id"]),
                }
                for row in relations
            }
        ),
    }
