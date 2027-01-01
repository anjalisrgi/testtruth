"""Integration tests for TestTruth controlled AST mutator and CLI workflows."""

import ast
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from testtruth.cli import main
from testtruth.mutator import _generate_mutated_sources, run_mutation_verification


class TestMutatorAndCLI(unittest.TestCase):
    def test_mutator_catches_survived_bugs_on_weak_tests_and_kills_on_strong(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "billing.py"
            t_weak = root / "test_billing_weak.py"
            t_strong = root / "test_billing_strong.py"

            sut.write_text(
                "def total_price(price, qty):\n"
                "    if qty <= 0:\n"
                "        return 0\n"
                "    return price * qty + 25\n",
                encoding="utf-8",
            )
            t_weak.write_text(
                "import unittest\nfrom billing import total_price\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertIsNotNone(total_price(100, 2))\n",
                encoding="utf-8",
            )
            t_strong.write_text(
                "import unittest\nfrom billing import total_price\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertEqual(total_price(100, 2), 225)\n"
                "        self.assertEqual(total_price(100, 0), 0)\n"
                "        self.assertEqual(total_price(100, 1), 125)\n",
                encoding="utf-8",
            )

            weak_rep = run_mutation_verification(root, sut, t_weak, max_mutants=10)
            self.assertGreater(weak_rep.survived_mutants, 0)
            self.assertLess(weak_rep.mutation_score_pct, 100.0)

            strong_rep = run_mutation_verification(root, sut, t_strong, max_mutants=10)
            self.assertEqual(strong_rep.survived_mutants, 0)
            self.assertEqual(strong_rep.mutation_score_pct, 100.0)

    def test_boolean_and_negation_mutants_survive_weak_and_die_on_strong(self) -> None:
        cases = [
            (
                "def allowed(a, b):\n    return a and b\n",
                "from sut import allowed\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n        self.assertTrue(allowed(True, True))\n",
                "from sut import allowed\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertTrue(allowed(True, True))\n"
                "        self.assertFalse(allowed(True, False))\n",
                "boolop (and -> or)",
            ),
            (
                "def blocked(x):\n    return not x\n",
                "from sut import blocked\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n        self.assertIsInstance(blocked(True), bool)\n",
                "from sut import blocked\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertFalse(blocked(True))\n"
                "        self.assertTrue(blocked(False))\n",
                "unaryop (not x -> x)",
            ),
        ]
        for source, weak, strong, kind in cases:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sut = root / "sut.py"
                sut.write_text(source, encoding="utf-8")
                for name, body, survived in (
                    ("test_weak.py", weak, 1),
                    ("test_strong.py", strong, 0),
                ):
                    test_file = root / name
                    test_file.write_text("import unittest\n" + body, encoding="utf-8")
                    rep = run_mutation_verification(root, sut, test_file, max_mutants=10)
                    self.assertEqual(rep.total_mutants, 1, kind)
                    self.assertEqual(rep.survived_mutants, survived, kind)
                    if survived:
                        self.assertEqual(rep.escaped_examples[0].mutation_kind, kind)

    def test_boolean_literals_and_boundary_constants(self) -> None:
        source = "values = (True, False, 0, 1, 2, 0.0, 1.0, '0', None)\n"
        expected = {
            "const (True -> False)": (0, False),
            "const (False -> True)": (1, True),
            "const (0 -> 1)": (2, 1),
            "const (1 -> 0)": (3, 0),
            "const (2 -> 1)": (4, 1),
        }
        mutants = _generate_mutated_sources(source, "sut.py", max_mutants=20)
        self.assertEqual(len(mutants), len(expected))
        self.assertEqual({mutant[1] for mutant in mutants}, set(expected))
        original = (True, False, 0, 1, 2, 0.0, 1.0, '0', None)
        for _, kind, _, _, mutated in mutants:
            with self.subTest(kind=kind):
                index, value = expected[kind]
                # Parse values without executing the generated source.
                actual = ast.literal_eval(ast.parse(mutated).body[0].value)
                wanted = list(original)
                wanted[index] = value
                self.assertEqual(actual, tuple(wanted))
                self.assertEqual(tuple(map(type, actual)), tuple(map(type, wanted)))

    def test_literal_mutations_respect_max_mutants(self) -> None:
        source = "values = (True, False, 0, 1)\n"
        mutants = _generate_mutated_sources(source, "sut.py", max_mutants=2)
        self.assertEqual(
            [mutant[1] for mutant in mutants],
            ["const (True -> False)", "const (False -> True)"],
        )

    def test_literal_mutants_are_reported_as_killed_or_surviving(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "sut.py"
            sut.write_text(
                "def flag():\n    return True\n"
                "def offset():\n    return 0\n",
                encoding="utf-8",
            )
            for name, assertions, survived in (
                ("test_weak.py", "        self.assertIsInstance(flag(), bool)\n"
                                 "        self.assertIsInstance(offset(), int)\n", 2),
                ("test_strong.py", "        self.assertIs(flag(), True)\n"
                                   "        self.assertEqual(offset(), 0)\n", 0),
            ):
                test_file = root / name
                test_file.write_text(
                    "import unittest\nfrom sut import flag, offset\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_ok(self):\n" + assertions,
                    encoding="utf-8",
                )
                rep = run_mutation_verification(root, sut, test_file)
                self.assertEqual(rep.total_mutants, 2)
                self.assertEqual(rep.survived_mutants, survived)
                self.assertEqual({o.mutation_kind for o in rep.outcomes},
                                 {"const (True -> False)", "const (0 -> 1)"})

    def test_cli_check_diff_and_demo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f1 = Path(tmp) / "test_old.py"
            f2 = Path(tmp) / "test_new.py"
            html_out = Path(tmp) / "demo.html"

            f1.write_text(
                "def test_x():\n    val = 200\n    assert val == 200\n",
                encoding="utf-8",
            )
            f2.write_text(
                "def test_x():\n    val = 200\n    assert val is not None\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_chk = main(["check", str(f2), "--format", "json"])
            self.assertEqual(rc_chk, 1)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["recommendation"], "REVIEW_REQUIRED")

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc_diff = main(["diff", str(f1), str(f2), "--format", "markdown"])
            self.assertEqual(rc_diff, 1)
            self.assertIn("TT102", buf2.getvalue())

            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc_demo = main(["demo", "--html", str(html_out)])
            self.assertEqual(rc_demo, 0)
            self.assertIn("TestTruth Demo", buf3.getvalue())
            self.assertIn("Weak AI-Style Tests", html_out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
