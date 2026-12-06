"""Generated mutants: each operator, stable IDs and order, the cap, and unusable sources (dat-prd.6)."""

import ast
import re
import types
import unittest

from delivery_assurance.evidence.mutation.mutation_domain import (
    BOOLEAN_FLIP,
    BOOLEAN_OPERATOR_SWAP,
    COMPARE_FLIP,
    INTEGER_INCREMENT,
    NOT_REMOVAL,
    RETURN_NONE,
    file_mutants,
    generate_mutants,
)
from delivery_assurance.platform.documents import GateError


def changed_lines(before, after):
    return [
        (old, new)
        for old, new in zip(before.splitlines(), after.splitlines(), strict=True)
        if old != new
    ]


class OperatorTests(unittest.TestCase):
    def only(self, source, operator):
        return [m for m in file_mutants("src/app.py", source) if m.operator == operator]

    def test_comparison_flips(self):
        cases = {
            "a == b": "a != b",
            "a != b": "a == b",
            "a < b": "a >= b",
            "a >= b": "a < b",
            "a > b": "a <= b",
            "a <= b": "a > b",
        }
        for before, after in cases.items():
            with self.subTest(before):
                (mutant,) = self.only(f"x = {before}\n", COMPARE_FLIP)
                self.assertEqual(mutant.source, f"x = {after}\n")
                self.assertEqual((mutant.line, mutant.column), (1, 6))

    def test_chained_comparison_flips_each_operator_separately(self):
        sources = [m.source for m in self.only("x = 0 < a <= 9\n", COMPARE_FLIP)]
        self.assertEqual(sources, ["x = 0 >= a <= 9\n", "x = 0 < a > 9\n"])

    def test_identity_and_membership_are_not_mutated(self):
        self.assertEqual(self.only("x = a is b or a in c\n", COMPARE_FLIP), [])

    def test_boolean_operators_swap_for_the_whole_expression(self):
        (mutant,) = self.only("x = a and b and c\n", BOOLEAN_OPERATOR_SWAP)
        self.assertEqual(mutant.source, "x = a or b or c\n")
        (mutant,) = self.only("x = a or b\n", BOOLEAN_OPERATOR_SWAP)
        self.assertEqual(mutant.source, "x = a and b\n")

    def test_ambiguous_operator_gap_is_skipped(self):
        source = "x = (a  # and so on\n     and b)\n"
        self.assertEqual(self.only(source, BOOLEAN_OPERATOR_SWAP), [])

    def test_not_removal(self):
        (mutant,) = self.only("x = not a\n", NOT_REMOVAL)
        self.assertEqual(mutant.source, "x = (a)\n")

    def test_boolean_constant_flip(self):
        sources = [m.source for m in self.only("x = True\ny = False\n", BOOLEAN_FLIP)]
        self.assertEqual(sources, ["x = False\ny = False\n", "x = True\ny = True\n"])
        self.assertEqual(self.only("x = True\n", INTEGER_INCREMENT), [])

    def test_integer_increment(self):
        sources = [m.source for m in self.only("x = 0\ny = -1\n", INTEGER_INCREMENT)]
        self.assertEqual(sources, ["x = 1\ny = -1\n", "x = 0\ny = -2\n"])
        self.assertEqual(self.only("x = 1.5\ny = 'one'\n", INTEGER_INCREMENT), [])

    def test_return_value_replacement(self):
        (mutant,) = self.only("def f(a):\n    return a + b\n", RETURN_NONE)
        self.assertEqual(mutant.source, "def f(a):\n    return None\n")
        self.assertEqual(mutant.label, "src/app.py:2 return-none")
        bare = "def f():\n    return\n\n\ndef g():\n    return None\n"
        self.assertEqual(self.only(bare, RETURN_NONE), [])

    def test_unicode_offsets_are_bytes(self):
        (mutant,) = self.only("x = 'é' == 'e'\n", COMPARE_FLIP)
        self.assertEqual(mutant.source, "x = 'é' != 'e'\n")

    def test_f_strings_are_left_alone(self):
        self.assertEqual(file_mutants("src/app.py", "x = f'{a == 1}'\n"), [])

    def test_every_mutant_changes_one_line_and_parses(self):
        source = "def f(a, b):\n    if a == b and not a:\n        return 1\n    return a > 2\n"
        mutants = file_mutants("src/app.py", source)
        self.assertEqual(len(mutants), 8)
        for mutant in mutants:
            ast.parse(mutant.source)
            self.assertEqual(len(changed_lines(source, mutant.source)), 1, mutant.label)


class GenerationTests(unittest.TestCase):
    SOURCES = types.MappingProxyType(
        {
            "src/b.py": "def g(a):\n    return a == 1\n",
            "src/a.py": "def f(a):\n    return a < 2\n",
        }
    )

    def test_same_input_gives_same_ids_in_path_line_column_order(self):
        first = generate_mutants(dict(self.SOURCES), 50)
        second = generate_mutants(dict(reversed(self.SOURCES.items())), 50)
        self.assertEqual([m.id for m in first], [m.id for m in second])
        self.assertEqual(len({m.id for m in first}), len(first))
        keys = [(m.path, m.line, m.column, m.operator) for m in first]
        self.assertEqual(keys, sorted(keys))
        self.assertTrue(all(re.fullmatch(r"m-[0-9a-f]{16}", m.id) for m in first))

    def test_ids_depend_on_the_replacement_and_location(self):
        before = {m.operator: m.id for m in file_mutants("src/a.py", "x = 1\n")}
        changed = {m.operator: m.id for m in file_mutants("src/a.py", "x = 2\n")}
        moved = {m.operator: m.id for m in file_mutants("src/a.py", "\nx = 1\n")}
        renamed = {m.operator: m.id for m in file_mutants("src/b.py", "x = 1\n")}
        for other in (changed, moved, renamed):
            self.assertNotEqual(before[INTEGER_INCREMENT], other[INTEGER_INCREMENT])
        unrelated = {m.operator: m.id for m in file_mutants("src/a.py", "x = 1  # note\n")}
        self.assertEqual(before, unrelated)

    def test_cap_boundaries(self):
        every = generate_mutants(self.SOURCES, 500)
        self.assertEqual(len(every), 6)
        self.assertEqual(generate_mutants(self.SOURCES, 1), every[:1])
        self.assertEqual(generate_mutants(self.SOURCES, 5), every[:5])
        self.assertEqual(generate_mutants(self.SOURCES, 6), every)
        self.assertEqual(generate_mutants(self.SOURCES, 7), every)
        self.assertEqual({m.path for m in generate_mutants(self.SOURCES, 3)}, {"src/a.py"})

    def test_files_without_mutation_sites_yield_nothing(self):
        self.assertEqual(generate_mutants({"src/a.py": "", "src/b.py": "import os\n"}, 50), ())

    def test_invalid_python_is_refused_with_its_line(self):
        with self.assertRaisesRegex(GateError, r"src/a.py is not valid Python at line 2"):
            generate_mutants({"src/a.py": "x = 1\ndef (:\n"}, 50)
        with self.assertRaisesRegex(GateError, "not valid Python"):
            file_mutants("src/a.py", "x = 1\0\n")


if __name__ == "__main__":
    unittest.main()
