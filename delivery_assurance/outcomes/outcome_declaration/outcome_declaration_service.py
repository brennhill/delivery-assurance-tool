"""Read protected Outcome Contract declarations from JSON or restricted YAML files."""

from pathlib import Path
from typing import Any

from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    MAX_DECLARATION_DEPTH,
    require,
    validate_tree,
)
from delivery_assurance.platform.documents import GateError, read_json

MAX_DECLARATION_BYTES = 1_000_000
_YAML_TAG_PREFIX = "tag:yaml.org,2002:"


def contained(root: Path, relative: object) -> Path:
    """Resolve a relative path that must stay inside ``root``."""
    if not isinstance(relative, str) or not relative:
        raise GateError("invalid relative path")
    path = Path(relative)
    require(not path.is_absolute() and ".." not in path.parts, f"unsafe path {relative!r}")
    resolved = (root / path).resolve()
    require(resolved.is_relative_to(root.resolve()), f"path escapes root: {relative}")
    return resolved


def read_document(path: Path) -> object:
    """Read a declaration of at most 1 MB; ``.yaml``/``.yml`` use the restricted YAML subset."""
    require(
        path.is_file() and path.stat().st_size <= MAX_DECLARATION_BYTES,
        f"missing/oversized document: {path}",
    )
    if path.suffix.lower() in {".yaml", ".yml"}:
        return _read_yaml(path)
    result: object = read_json(path, "outcome declaration")
    validate_tree(result)
    return result


# PyYAML ships no type information; nodes are inspected only through their tag and value.
def _yaml_value(node: Any) -> object:  # noqa: ANN401
    tag = node.tag.removeprefix(_YAML_TAG_PREFIX)
    if tag == "map":
        result: dict[str, object] = {}
        for key, value in node.value:
            name = _yaml_value(key)
            if not isinstance(name, str) or name == "<<":
                raise GateError("YAML mapping keys must be strings and not merge keys")
            require(name not in result, f"duplicate YAML key {name!r}")
            result[name] = _yaml_value(value)
        return result
    if tag == "seq":
        return [_yaml_value(value) for value in node.value]
    if tag == "str":
        return str(node.value)
    if tag == "bool" and node.value in {"true", "false"}:
        return node.value == "true"
    if tag == "null" and node.value == "null":
        return None
    if tag == "int" and str(int(node.value)) == node.value:
        return int(node.value)
    raise GateError(f"unsupported or ambiguous YAML scalar: {node.value!r}")


def _check_yaml_events(source: str) -> None:
    """Refuse anchors, aliases and explicit tags, and bound nesting before composing nodes."""
    import yaml  # type: ignore[import-untyped]  # noqa: PLC0415 — only outcome commands parse YAML.

    depth = 0
    for event in yaml.parse(source, Loader=yaml.SafeLoader):
        require(
            not getattr(event, "anchor", None) and not getattr(event, "tag", None),
            "YAML anchors, aliases and explicit tags are unsupported",
        )
        if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            depth += 1
            require(depth <= MAX_DECLARATION_DEPTH, "declaration nesting exceeds 32")
        elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            depth -= 1


def _read_yaml(path: Path) -> object:
    import yaml  # noqa: PLC0415 — only outcome commands parse YAML.

    try:
        source = path.read_text(encoding="utf-8")
        _check_yaml_events(source)
        root = yaml.compose(source, Loader=yaml.SafeLoader)
        require(root is not None, "empty YAML document")
        result = _yaml_value(root)
        validate_tree(result)
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        raise GateError(f"invalid YAML declaration {path}: {error}") from error
    return result
