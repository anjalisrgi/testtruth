"""Regression tests for explicit mutation outcomes, score formulas, and runner diagnostics."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from testtruth.models import (
    OUTCOME_ERROR,
    OUTCOME_INVALID_MUTANT,
    OUTCOME_KILLED,
    OUTCOME_SURVIVED,
    OUTCOME_TIMEOUT,
    MutantOutcome,
    MutationReport,
    TestTruthReport,
)
from testtruth.mutator import (
    _build_mutation_report,
    _classify_runner_outcome,
    run_mutation_verification,
)
from testtruth.reporter import (
    format_github_annotations,
    format_markdown_report,
    format_sarif_report,
    format_text_report,
    render_testtruth_html,
)


def _proc(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["python"], returncode=returncode, stdout=stdout, stderr=stderr)


class TestMutationOutcomes(unittest.TestCase):
    def test_classifier_distinguishes_unittest_and_pytest_exit_codes(self) -> None:
        self.assertEqual(
            _classify_runner_outcome("unittest", 0, "Ran 2 tests in 0.01s\n\nOK")[0],
            OUTCOME_SURVIVED,
        )
        self.assertEqual(
            _classify_runner_outcome("unittest", 0, "Ran 0 tests in 0.00s\n\nOK")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("unittest", 5, "Ran 0 tests in 0.00s\n\nNO TESTS RAN")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome(
                "unittest", 1, "F\nFAIL: test_x (t.T)\nAssertionError: 1 != 2\nRan 1 test in 0.01s\nFAILED (failures=1)"
            )[0],
            OUTCOME_KILLED,
        )
        self.assertEqual(
            _classify_runner_outcome(
                "unittest",
                1,
                "ERROR: test_sut (unittest.loader._FailedTest.test_sut)\nImportError: Failed to import test module",
            )[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("unittest", 1, "unexpected crash with no summary")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("unittest", 1, "SyntaxError: invalid syntax")[0],
            OUTCOME_INVALID_MUTANT,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 0, "2 passed in 0.01s")[0],
            OUTCOME_SURVIVED,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 1, "1 failed in 0.01s\nAssertionError: boom")[0],
            OUTCOME_KILLED,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 1, "No module named pytest")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 2, "ERROR collecting test_sut.py\nModuleNotFoundError: nope")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 5, "no tests ran")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 3, "INTERNALERROR> boom")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 4, "usage: pytest")[0],
            OUTCOME_ERROR,
        )
        # Phase 1: setup/teardown, runtime/infra errors, substring traps, and all-skipped suites
        self.assertEqual(
            _classify_runner_outcome(
                "unittest",
                1,
                "E\nERROR: setUpClass (test_sut.T)\nRuntimeError: DB unavailable\nRan 0 tests in 0.00s\nFAILED (errors=1)",
            )[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome(
                "unittest",
                1,
                "E\nERROR: test_ok (test_sut.T)\nTraceback:\n  in setUp\nOSError: disk full\nRan 1 test in 0.01s\nFAILED (errors=1)",
            )[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome(
                "unittest",
                1,
                "E\nERROR: test_calc (test_sut.T)\nRuntimeError: service down\nRan 1 test in 0.01s\nFAILED (errors=1)",
            )[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("unittest", 0, "Ran 2 tests in 0.00s\n\nOK (skipped=2)")[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome(
                "pytest", 1, "ERROR at setup of test_calc\n1 error in 0.01s"
            )[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome(
                "pytest", 1, "RuntimeError: failed to connect to fixture\n1 error in 0.01s"
            )[0],
            OUTCOME_ERROR,
        )
        self.assertEqual(
            _classify_runner_outcome("pytest", 0, "2 skipped in 0.01s")[0],
            OUTCOME_ERROR,
        )

    def test_interrupted_sarif_github_and_invalid_max_mutants(self) -> None:
        outcome = MutantOutcome("MUT-001", "sut.py", 1, "binop", "a+b", "a-b", True, "caught")
        m_rep = _build_mutation_report([outcome], runner="unittest", interrupted=True)
        rep = TestTruthReport(scanned_files=1, scanned_tests=1, mutation_report=m_rep, recommendation="INCOMPLETE")
        self.assertEqual(rep.exit_code, 1)
        self.assertIn("interrupted", format_github_annotations(rep).lower())
        sarif = json.loads(format_sarif_report(rep))
        self.assertIn("MUTATION_INTERRUPTED", [r["ruleId"] for r in sarif["runs"][0]["results"]])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "s.py"
            tests = root / "t.py"
            sut.write_text("x = 1\n", encoding="utf-8")
            tests.write_text("import unittest\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "max_mutants"):
                run_mutation_verification(root, sut, tests, max_mutants=0)

    def test_acceptance_eight_kills_one_survivor_one_timeout_across_all_reports(self) -> None:
        outcomes = [
            MutantOutcome(f"MUT-{i:03d}", "sut.py", i, "binop (+ -> -)", "a + b", "a - b", True, "killed", OUTCOME_KILLED, 1, "AssertionError")
            for i in range(1, 9)
        ]
        outcomes.append(
            MutantOutcome("MUT-009", "sut.py", 9, "const (0 -> 1)", "0", "1", False, "survived", OUTCOME_SURVIVED, 0, "passed")
        )
        outcomes.append(
            MutantOutcome("MUT-010", "sut.py", 10, "compare (< -> <=)", "x < 1", "x <= 1", False, "timeout", OUTCOME_TIMEOUT, None, "Timed out after 10s")
        )
        m_rep = _build_mutation_report(outcomes, runner="unittest", interrupted=False)
        self.assertEqual(m_rep.total_mutants, 10)
        self.assertEqual(m_rep.killed_mutants, 8)
        self.assertEqual(m_rep.survived_mutants, 1)
        self.assertEqual(m_rep.timeout_mutants, 1)
        self.assertEqual(m_rep.valid_mutants, 9)
        self.assertEqual(m_rep.excluded_mutants, 1)
        self.assertEqual(m_rep.mutation_score_pct, 88.89)
        self.assertEqual(m_rep.score_status, "available")
        self.assertFalse(m_rep.complete)

        report = TestTruthReport(scanned_files=1, scanned_tests=1, mutation_report=m_rep, recommendation="REVIEW_REQUIRED")
        self.assertEqual(report.exit_code, 1)

        text = format_text_report(report)
        md = format_markdown_report(report)
        gh = format_github_annotations(report)
        html = render_testtruth_html(report)
        sarif = json.loads(format_sarif_report(report))
        summary = sarif["runs"][0]["properties"]["mutationSummary"]

        for rendered in (text, md, html):
            self.assertIn("88.89%", rendered)
            self.assertIn("8/9", rendered)
        self.assertIn("[TIMEOUT]", text)
        self.assertIn("MUT-010", md)
        self.assertIn("::warning file=sut.py,line=10::MUT-010 TIMEOUT", gh)
        self.assertIn("TIMEOUT", html)
        self.assertEqual(summary["mutationScorePct"], 88.89)
        self.assertEqual(summary["validMutants"], 9)
        self.assertEqual(summary["excludedMutants"], 1)
        self.assertFalse(summary["complete"])
        rule_ids = [r["ruleId"] for r in sarif["runs"][0]["results"]]
        self.assertEqual(rule_ids, ["MUTATION_SURVIVED", "MUTATION_TIMEOUT"])

    def test_zero_mutants_unavailable_and_gate_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "empty.py"
            tests = root / "test_empty.py"
            sut.write_text("# comment only\n", encoding="utf-8")
            tests.write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            m_rep = run_mutation_verification(root, sut, tests)
            self.assertEqual(m_rep.total_mutants, 0)
            self.assertEqual(m_rep.valid_mutants, 0)
            self.assertIsNone(m_rep.mutation_score_pct)
            self.assertEqual(m_rep.score_status, "unavailable")

            rep = TestTruthReport(scanned_files=1, scanned_tests=1, mutation_report=m_rep, recommendation="INCOMPLETE")
            self.assertEqual(rep.exit_code, 1)
            self.assertIn("N/A", format_text_report(rep))
            self.assertIn("N/A", format_markdown_report(rep))
            self.assertIn("N/A", render_testtruth_html(rep))
            self.assertIn("score=N/A", format_github_annotations(rep))
            sarif = json.loads(format_sarif_report(rep))
            self.assertEqual(sarif["runs"][0]["results"][0]["ruleId"], "MUTATION_UNAVAILABLE")

    def test_timeout_collection_missing_runner_and_baseline_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "sut.py"
            tests = root / "test_sut.py"
            original = "def add(a, b):\n    return a + b\n"
            sut.write_text(original, encoding="utf-8")
            tests.write_text(
                "import unittest\nfrom sut import add\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
                encoding="utf-8",
            )

            # Timeout mocked on mutant run must NOT count as killed
            with patch(
                "testtruth.mutator.subprocess.run",
                side_effect=[_proc(0, stderr="Ran 1 test in 0.01s\n\nOK"), subprocess.TimeoutExpired(cmd=["py"], timeout=10)],
            ):
                rep_to = run_mutation_verification(root, sut, tests, max_mutants=1)
            self.assertEqual(rep_to.killed_mutants, 0)
            self.assertEqual(rep_to.timeout_mutants, 1)
            self.assertEqual(rep_to.valid_mutants, 0)
            self.assertIsNone(rep_to.mutation_score_pct)
            self.assertEqual(rep_to.score_status, "unavailable")
            self.assertFalse(rep_to.complete)
            self.assertEqual(rep_to.outcomes[0].status, OUTCOME_TIMEOUT)
            self.assertEqual(sut.read_text(encoding="utf-8"), original)

            # Collection/import error on mutant run must NOT count as killed
            with patch(
                "testtruth.mutator.subprocess.run",
                side_effect=[
                    _proc(0, stderr="Ran 1 test in 0.01s\n\nOK"),
                    _proc(1, stderr="ERROR: test_sut (unittest.loader._FailedTest.test_sut)\nImportError: Failed to import test module"),
                ],
            ):
                rep_err = run_mutation_verification(root, sut, tests, max_mutants=1)
            self.assertEqual(rep_err.killed_mutants, 0)
            self.assertEqual(rep_err.error_mutants, 1)
            self.assertEqual(rep_err.outcomes[0].status, OUTCOME_ERROR)

            # Missing runner on mutant run must NOT count as killed
            with patch(
                "testtruth.mutator.subprocess.run",
                side_effect=[
                    _proc(0, stderr="Ran 1 test in 0.01s\n\nOK"),
                    FileNotFoundError("python executable missing"),
                ],
            ):
                rep_miss = run_mutation_verification(root, sut, tests, max_mutants=1)
            self.assertEqual(rep_miss.killed_mutants, 0)
            self.assertEqual(rep_miss.error_mutants, 1)
            self.assertIn("missing", rep_miss.outcomes[0].reason.lower())

            # Failed baseline raises hard stop
            with patch(
                "testtruth.mutator.subprocess.run",
                return_value=_proc(1, stderr="FAIL: test_add\nRan 1 test in 0.01s\nFAILED (failures=1)"),
            ):
                with self.assertRaisesRegex(RuntimeError, "Baseline tests failed"):
                    run_mutation_verification(root, sut, tests, max_mutants=1)

    def test_invalid_source_invalid_mutant_and_interrupted_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "sut.py"
            tests = root / "test_sut.py"
            original = "def calc(a, b):\n    return a + b\n"
            sut.write_text(original, encoding="utf-8")
            tests.write_text(
                "import unittest\nfrom sut import calc\nclass T(unittest.TestCase):\n    def test_calc(self):\n        self.assertEqual(calc(2, 3), 5)\n",
                encoding="utf-8",
            )

            # Invalid generated mutant is excluded before launching subprocess
            with patch(
                "testtruth.mutator._generate_mutated_sources",
                return_value=[(2, "broken", "return a + b", "return a +", "def calc(a, b):\n    return a +\n")],
            ):
                rep_inv = run_mutation_verification(root, sut, tests, max_mutants=1)
            self.assertEqual(rep_inv.invalid_mutants, 1)
            self.assertEqual(rep_inv.killed_mutants, 0)
            self.assertIsNone(rep_inv.mutation_score_pct)
            self.assertEqual(rep_inv.outcomes[0].status, OUTCOME_INVALID_MUTANT)

            # Invalid original source raises clear hard stop when baseline doesn't import it
            bad = root / "bad.py"
            bad.write_text("def broken(:\n    pass\n", encoding="utf-8")
            unrel_test = root / "test_unrel.py"
            unrel_test.write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(2, 2)\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "invalid Python syntax"):
                run_mutation_verification(root, bad, unrel_test)

            # Interrupted execution returns partial incomplete report and preserves original source
            with patch(
                "testtruth.mutator.subprocess.run",
                side_effect=[
                    _proc(0, stderr="Ran 1 test in 0.01s\n\nOK"),
                    _proc(1, stderr="FAIL: test_calc\nAssertionError: 5 != -1\nRan 1 test in 0.01s\nFAILED (failures=1)"),
                    KeyboardInterrupt(),
                ],
            ), patch(
                "testtruth.mutator._generate_mutated_sources",
                return_value=[
                    (2, "binop (+ -> -)", "return a + b", "return a - b", "def calc(a, b):\n    return a - b\n"),
                    (2, "const (1 -> 0)", "return a + b", "return a + b", "def calc(a, b):\n    return a + b\n"),
                ],
            ):
                rep_int = run_mutation_verification(root, sut, tests, max_mutants=2)
            self.assertTrue(rep_int.interrupted)
            self.assertFalse(rep_int.complete)
            self.assertEqual(rep_int.killed_mutants, 1)
            self.assertEqual(rep_int.total_mutants, 1)
            self.assertEqual(rep_int.mutation_score_pct, 100.0)
            self.assertEqual(sut.read_text(encoding="utf-8"), original)

    def test_legacy_consumer_positional_model_compatibility(self) -> None:
        outcome = MutantOutcome("MUT-001", "sut.py", 1, "binop", "a+b", "a-b", True, "caught")
        self.assertEqual(outcome.status, OUTCOME_KILLED)
        legacy_rep = MutationReport(1, 1, 0, 100.0, (), (outcome,))
        payload = legacy_rep.to_dict()
        for key in ("total_mutants", "killed_mutants", "survived_mutants", "mutation_score_pct", "escaped_examples", "outcomes"):
            self.assertIn(key, payload)
        self.assertEqual(payload["valid_mutants"], 1)
        self.assertEqual(payload["score_status"], "available")

    def test_real_tiny_end_to_end_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "calc.py"
            tests = root / "test_calc.py"
            original = "def add(a, b):\n    return a + b\n"
            sut.write_text(original, encoding="utf-8")
            tests.write_text(
                "import unittest\nfrom calc import add\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
                encoding="utf-8",
            )
            rep = run_mutation_verification(root, sut, tests, max_mutants=1)
            self.assertEqual(rep.killed_mutants, 1)
            self.assertEqual(rep.survived_mutants, 0)
            self.assertEqual(rep.excluded_mutants, 0)
            self.assertEqual(rep.mutation_score_pct, 100.0)
            self.assertTrue(rep.complete)
            self.assertEqual(rep.outcomes[0].status, OUTCOME_KILLED)
            self.assertEqual(sut.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
