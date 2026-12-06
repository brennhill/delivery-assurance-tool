"""Generate deterministic mutants of Python source with a small set of AST operators.

Each mutant replaces one source span, so the rest of the file stays byte-for-byte identical.
Mutants are ordered by (path, line, column, operator) and identified by a digest of the path,
operator, location and replacement, so the same source always yields the same mutant IDs.
"""

import ast
import bisect
import hashlib
import json
import re
import warnings
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from delivery_assurance.platform.documents import GateError

COMPARE_FLIP = "compare-flip"
BOOLEAN_OPERATOR_SWAP = "boolean-operator-swap"
NOT_REMOVAL = "not-removal"
BOOLEAN_FLIP = "boolean-flip"
INTEGER_INCREMENT = "integer-increment"
RETURN_NONE = "return-none"

_FLIPPED_COMPARISONS: MappingProxyType[type[ast.cmpop], tuple[str, str]] = MappingProxyType(
    {
        ast.Eq: ("==", "!="),
        ast.NotEq: ("!=", "=="),
        ast.Lt: ("<", ">="),
        ast.GtE: (">=", "<"),
        ast.Gt: (">", "<="),
        ast.LtE: ("<=", ">"),
    }
)
_SWAPPED_BOOLEAN_OPERATORS: MappingProxyType[type[ast.boolop], tuple[str, str]] = MappingProxyType(
    {
        ast.And: ("and", "or"),
        ast.Or: ("or", "and"),
    }
)


@dataclass(frozen=True)
class Mutant:
    """One generated fault: ``source`` is the whole mutated file at ``path``."""

    id: str
    path: str
    line: int
    column: int
    operator: str
    replacement: str
    source: str

    @property
    def label(self) -> str:
        return f"{self.path}:{self.line} {self.operator}"


@dataclass(frozen=True)
class _Edit:
    """Replace the byte span ``start``..``end`` of the original file with ``text``."""

    line: int
    column: int
    operator: str
    start: int
    end: int
    text: str


class _Source:
    """Byte offsets for AST positions, which count UTF-8 bytes within each line."""

    def __init__(self, source: str) -> None:
        self.data = source.encode("utf-8")
        self.starts = [0]
        for line in self.data.splitlines(keepends=True):
            self.starts.append(self.starts[-1] + len(line))

    def offset(self, line: int, column: int) -> int:
        return self.starts[line - 1] + column

    def position(self, offset: int) -> tuple[int, int]:
        """Return the 1-based line and byte column of an offset."""
        line = bisect.bisect_right(self.starts, offset)
        return line, offset - self.starts[line - 1]

    def span(self, node: ast.expr) -> tuple[int, int]:
        end_line, end_column = node.end_lineno, node.end_col_offset
        if end_line is None or end_column is None:  # pragma: no cover - parsed nodes have ends
            raise GateError("the parser returned an expression without an end position")
        return self.offset(node.lineno, node.col_offset), self.offset(end_line, end_column)

    def text(self, start: int, end: int) -> str:
        return self.data[start:end].decode("utf-8")


def _token_edit(
    source: _Source, gap: tuple[int, int], pattern: str, replacement: str
) -> tuple[int, int, str] | None:
    """Replace the single operator token between two operands, or skip an ambiguous gap."""
    found = list(re.finditer(pattern, source.text(*gap)))
    if len(found) != 1:
        return None
    start = gap[0] + len(source.text(gap[0], gap[1])[: found[0].start()].encode("utf-8"))
    return start, start + len(found[0].group().encode("utf-8")), replacement


def _symbol(token: str) -> str:
    return r"(?<![<>=!])" + re.escape(token) + r"(?![<>=])"


def _compare_edits(source: _Source, node: ast.Compare) -> Iterator[_Edit]:
    operands = [node.left, *node.comparators]
    for index, operator in enumerate(node.ops):
        flip = _FLIPPED_COMPARISONS.get(type(operator))
        if flip is None:
            continue
        gap = (source.span(operands[index])[1], source.span(operands[index + 1])[0])
        edit = _token_edit(source, gap, _symbol(flip[0]), flip[1])
        if edit is not None:
            start, end, text = edit
            yield _Edit(*source.position(start), COMPARE_FLIP, start, end, text)


def _boolean_operator_edits(source: _Source, node: ast.BoolOp) -> Iterator[_Edit]:
    """Swap every ``and``/``or`` of one expression, so its grouping does not change."""
    old, new = _SWAPPED_BOOLEAN_OPERATORS[type(node.op)]
    edits = []
    for left, right in zip(node.values, node.values[1:], strict=False):
        edit = _token_edit(
            source, (source.span(left)[1], source.span(right)[0]), rf"\b{old}\b", new
        )
        if edit is None:
            return
        edits.append(edit)
    start, end = source.span(node)
    text = source.data[start:end]
    for edit_start, edit_end, replacement in reversed(edits):
        text = text[: edit_start - start] + replacement.encode("utf-8") + text[edit_end - start :]
    yield _Edit(node.lineno, node.col_offset, BOOLEAN_OPERATOR_SWAP, start, end, text.decode())


def _expression_edits(source: _Source, node: ast.expr) -> Iterator[_Edit]:
    match node:
        case ast.Compare():
            yield from _compare_edits(source, node)
        case ast.BoolOp():
            yield from _boolean_operator_edits(source, node)
        case ast.UnaryOp(op=ast.Not(), operand=operand):
            start, end = source.span(node)
            operand_text = source.text(*source.span(operand))
            yield _Edit(node.lineno, node.col_offset, NOT_REMOVAL, start, end, f"({operand_text})")
        case ast.Constant(value=bool(value)):
            yield _Edit(
                node.lineno, node.col_offset, BOOLEAN_FLIP, *source.span(node), str(not value)
            )
        case ast.Constant(value=int(value)):
            yield _Edit(
                node.lineno, node.col_offset, INTEGER_INCREMENT, *source.span(node), str(value + 1)
            )


def _edits(source: _Source, tree: ast.AST) -> Iterator[_Edit]:
    """Walk the tree, skipping f-strings, whose inner positions are unreliable on Python 3.11."""
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.JoinedStr):
            continue
        if isinstance(node, ast.Return) and node.value is not None:
            value = node.value
            if not (isinstance(value, ast.Constant) and value.value is None):
                yield _Edit(node.lineno, node.col_offset, RETURN_NONE, *source.span(value), "None")
        if isinstance(node, ast.expr):
            yield from _expression_edits(source, node)
        pending.extend(ast.iter_child_nodes(node))


def _mutant_id(path: str, edit: _Edit) -> str:
    location = [path, edit.operator, edit.line, edit.column, edit.start, edit.end, edit.text]
    encoded = json.dumps(location, separators=(",", ":")).encode("utf-8")
    return "m-" + hashlib.sha256(encoded).hexdigest()[:16]


def _parse(source: str, path: str) -> ast.Module:
    """Parse without echoing the subject's own syntax warnings into the run output."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(source, filename=path)


def file_mutants(path: str, source: str) -> list[Mutant]:
    """Return every mutant of one file that still parses, in stable order."""
    try:
        tree = _parse(source, path)
    except (SyntaxError, ValueError) as error:
        line = getattr(error, "lineno", None)
        where = f" at line {line}" if line else ""
        raise GateError(f"cannot generate mutants: {path} is not valid Python{where}") from None
    located = _Source(source)
    mutants = []
    for edit in _edits(located, tree):
        mutated = located.data[: edit.start] + edit.text.encode("utf-8") + located.data[edit.end :]
        text = mutated.decode("utf-8")
        try:
            _parse(text, path)
        except SyntaxError:  # pragma: no cover - every operator keeps valid syntax
            continue
        mutants.append(
            Mutant(
                _mutant_id(path, edit),
                path,
                edit.line,
                edit.column,
                edit.operator,
                edit.text,
                text,
            )
        )
    return sorted(mutants, key=lambda item: (item.line, item.column, item.operator, item.id))


def generate_mutants(sources: Mapping[str, str], max_mutants: int) -> tuple[Mutant, ...]:
    """Return the first ``max_mutants`` mutants across files, ordered by path then location."""
    mutants = [mutant for path in sorted(sources) for mutant in file_mutants(path, sources[path])]
    return tuple(mutants[:max_mutants])
