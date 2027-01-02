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
from testtruth.models import TestFinding, TestTruthReport
from testtruth.mutator import _generate_mutated_sources, run_mutation_verification
from testtruth.reporter import format_sarif_report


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

    def test_cli_mutate_validates_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sut.py"
            suite = root / "test_sut.py"
            source.write_text("def inc(n):\n    return n + 1\n", encoding="utf-8")
            suite.write_text(
                "import unittest\nfrom sut import inc\n"
                "class TestInc(unittest.TestCase):\n"
                "    def test_inc(self):\n        self.assertEqual(inc(2), 3)\n",
                encoding="utf-8",
            )

            def mutate(src: Path, tests: Path, limit: str) -> int:
                return main([
                    "mutate", "--root", str(root), "--src", str(src), "--tests", str(tests),
                    "--max-mutants", limit, "--format", "json",
                ])

            for src, tests, limit, option, detail in (
                (root / "missing_source.py", suite, "1", "--src", "missing_source.py"),
                (source, root / "test_missing.py", "1", "--tests", "test_missing.py"),
                (source, suite, "0", "--max-mutants", "positive integer"),
                (source, suite, "-1", "--max-mutants", "positive integer"),
            ):
                with self.subTest(option=option, limit=limit):
                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        with self.assertRaises(SystemExit) as exc:
                            mutate(src, tests, limit)
                    self.assertEqual(exc.exception.code, 2)
                    self.assertEqual(out.getvalue(), "")
                    diagnostic = err.getvalue().splitlines()[-1]
                    self.assertIn(option, diagnostic)
                    self.assertIn(detail, diagnostic)
                    self.assertNotIn("Traceback", err.getvalue())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = mutate(source, suite, "1")
            self.assertEqual(rc, 0)
            report = json.loads(buf.getvalue())["mutation_report"]
            self.assertEqual(report["total_mutants"], 1)
            self.assertEqual(report["killed_mutants"], 1)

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
    def test_cli_sarif_reports_findings_with_correct_location(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_file = Path(tmp) / "test_weak.py"
            test_file.write_text(
                "def test_weak():\n"
                "    assert True\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["check", str(test_file), "--format", "sarif"])

            payload = json.loads(buf.getvalue())
            run = payload["runs"][0]

            self.assertEqual(rc, 1)
            self.assertEqual(payload["version"], "2.1.0")
            self.assertEqual(run["tool"]["driver"]["name"], "TestTruth")
            self.assertIn("TT003", [r["id"] for r in run["tool"]["driver"]["rules"]])

            result = next(r for r in run["results"] if r["ruleId"] == "TT003")
            self.assertEqual(result["level"], "error")
            self.assertEqual(
                result["locations"][0]["physicalLocation"]["region"]["startLine"],
                2,
            )

    def test_cli_sarif_returns_empty_results_for_clean_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_file = Path(tmp) / "test_clean.py"
            test_file.write_text(
                "def test_value():\n"
                "    assert 2 + 2 == 4\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["check", str(test_file), "--format", "sarif"])

            payload = json.loads(buf.getvalue())
            run = payload["runs"][0]

            self.assertEqual(rc, 0)
            self.assertEqual(payload["version"], "2.1.0")
            self.assertEqual(run["results"], [])
            self.assertEqual(run["tool"]["driver"]["rules"], [])


    def test_cli_sarif_formats_diff_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_file = Path(tmp) / "test_old.py"
            new_file = Path(tmp) / "test_new.py"
            old_file.write_text(
                "def test_value():\n    value = 200\n    assert value == 200\n",
                encoding="utf-8",
            )
            new_file.write_text(
                "def test_value():\n    value = 200\n    assert value is not None\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["diff", str(old_file), str(new_file), "--format", "sarif"])

            payload = json.loads(buf.getvalue())
            run = payload["runs"][0]
            self.assertEqual(rc, 1)
            result = next(item for item in run["results"] if item["ruleId"] == "TT102")
            self.assertEqual(result["level"], "error")
            self.assertGreaterEqual(
                result["locations"][0]["physicalLocation"]["region"]["startLine"],
                1,
            )

    def test_cli_sarif_reports_surviving_mutants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_file = root / "sut.py"
            test_file = root / "test_sut.py"
            source_file.write_text(
                "def allowed(a, b):\n    return a and b\n",
                encoding="utf-8",
            )
            test_file.write_text(
                "import unittest\n"
                "from sut import allowed\n"
                "class TestAllowed(unittest.TestCase):\n"
                "    def test_result_is_boolean(self):\n"
                "        self.assertIsInstance(allowed(True, False), bool)\n",
                encoding="utf-8",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main([
                    "mutate",
                    "--root", str(root),
                    "--src", str(source_file),
                    "--tests", str(test_file),
                    "--format", "sarif",
                ])

            payload = json.loads(buf.getvalue())
            run = payload["runs"][0]
            self.assertEqual(rc, 1)
            result = next(
                item for item in run["results"]
                if item["ruleId"] == "MUTATION_SURVIVED"
            )
            self.assertEqual(result["level"], "error")
            self.assertEqual(result["properties"]["mutationKind"], "boolop (and -> or)")
            self.assertEqual(
                result["locations"][0]["physicalLocation"]["region"]["startLine"],
                2,
            )

    def test_sarif_uri_is_relative_and_percent_encoded(self) -> None:
        finding = TestFinding(
            code="TT003",
            severity="high",
            category="vacuous_assertion",
            file_path=str(Path.cwd() / "tests" / "my test.py"),
            line=1,
            test_name="test_x",
            message="Vacuous assertion",
        )
        report = TestTruthReport(scanned_files=1, scanned_tests=1, findings=(finding,))
        run = json.loads(format_sarif_report(report))["runs"][0]
        location = run["results"][0]["locations"][0]["physicalLocation"]
        self.assertEqual(location["artifactLocation"]["uri"], "tests/my%20test.py")

    def test_cli_mutate_error_handling_for_missing_paths_and_max_mutants(self) -> None:
        from testtruth.cli import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "mod.py"
            tst = root / "test_mod.py"
            src.write_text("def inc(x):\n    return x + 1\n", encoding="utf-8")
            tst.write_text(
                "import unittest\nfrom mod import inc\n\nclass T(unittest.TestCase):\n    def test_inc(self):\n        self.assertEqual(inc(1), 2)\n",
                encoding="utf-8",
            )
            cases = [
                ["mutate", "--root", str(root), "--src", str(root / "missing.py"), "--tests", str(tst)],
                ["mutate", "--root", str(root), "--src", str(src), "--tests", str(root / "missing_tests.py")],
                ["mutate", "--root", str(root), "--src", str(src), "--tests", str(tst), "--max-mutants", "0"],
                ["mutate", "--root", str(root), "--src", str(src), "--tests", str(tst), "--max-mutants", "-1"],
            ]
            for argv in cases:
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    cli_main(argv)
                self.assertEqual(ctx.exception.code, 2)
                self.assertNotIn("Traceback", err.getvalue())
                self.assertTrue(err.getvalue().strip())


if __name__ == "__main__":
    unittest.main()
