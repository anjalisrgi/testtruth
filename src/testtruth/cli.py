"""Command-line interface (`testtruth`) for AST test verification and mutation checks."""

from __future__ import annotations

import argparse
import json
import math
import tempfile
from pathlib import Path

from testtruth._version import __version__
from testtruth.analyzer import analyze_paths
from testtruth.diff_check import diff_git_revision, diff_test_files
from testtruth.models import TestTruthReport
from testtruth.mutator import run_mutation_verification
from testtruth.reporter import (
    format_github_annotations,
    format_markdown_report,
    format_text_report,
    format_sarif_report,
    render_testtruth_html,
)

_DEMO_SUT = '''def process_refund(order_amount: int, fee: int) -> dict:
    """Compute refund payout safely after fee deduction."""
    if order_amount <= 0:
        return {"status": "INVALID", "amount": 0}
    payout = order_amount - fee
    if payout < 0:
        return {"status": "REJECTED", "amount": 0}
    return {"status": "SUCCESS", "amount": payout}
'''

_DEMO_WEAK_TESTS = '''import unittest
from refund_service import process_refund

class TestRefundWeak(unittest.TestCase):
    def test_refund_not_none(self):
        result = process_refund(5000, 100)
        assert result is not None

    def test_refund_has_status(self):
        result = process_refund(5000, 100)
        assert result["status"] != "ERROR"
        assert True
'''

_DEMO_STRONG_TESTS = '''import unittest
from refund_service import process_refund

class TestRefundStrong(unittest.TestCase):
    def test_refund_deducts_fee_and_sets_success(self):
        result = process_refund(5000, 100)
        assert result["status"] == "SUCCESS"
        assert result["amount"] == 4900

    def test_refund_invalid_and_boundary_payouts(self):
        assert process_refund(0, 10) == {"status": "INVALID", "amount": 0}
        assert process_refund(1, 0) == {"status": "SUCCESS", "amount": 1}
        assert process_refund(50, 100) == {"status": "REJECTED", "amount": 0}
        assert process_refund(100, 100) == {"status": "SUCCESS", "amount": 0}
'''


def _emit(report: TestTruthReport, fmt: str, html_out: Path | None) -> int:
    if html_out is not None:
        html_out.write_text(render_testtruth_html(report), encoding="utf-8")
    if fmt == "json":
        print(json.dumps(report.to_dict(), indent=2))
    elif fmt == "markdown":
        print(format_markdown_report(report))
    elif fmt == "github":
        print(format_github_annotations(report))
    elif fmt == "sarif":
        print(format_sarif_report(report))
    else:
        print(format_text_report(report))
    return report.exit_code


def main(argv: list[str] | None = None) -> int:
    """Entry point for the ``testtruth`` CLI."""
    parser = argparse.ArgumentParser(
        prog="testtruth",
        description="Your tests passed. But would they catch a real bug?",
    )
    parser.add_argument("--version", action="version", version=f"testtruth {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_chk = sub.add_parser("check", help="Inspect Python tests for weak, vacuous, skipped, or over-mocked tests.")
    p_chk.add_argument("paths", nargs="+", type=Path, help="Test files or directories.")
    p_chk.add_argument("--format", choices=("text", "json", "markdown", "github", "sarif"), default="text")
    p_chk.add_argument("--html", type=Path, default=None)

    p_diff = sub.add_parser("diff", help="Detect deleted/weakened assertions and skips between files or git refs.")
    p_diff.add_argument("old_file", type=Path, nargs="?", default=None)
    p_diff.add_argument("new_file", type=Path, nargs="?", default=None)
    p_diff.add_argument("--git-ref", default=None, help="Compare working tree tests against a git revision (e.g. HEAD~1).")
    p_diff.add_argument("--repo-root", type=Path, default=Path("."))
    p_diff.add_argument("--format", choices=("text", "json", "markdown", "github", "sarif"), default="text")
    p_diff.add_argument("--html", type=Path, default=None)

    p_mut = sub.add_parser("mutate", help="Run controlled AST mutations to verify tests actually catch real bugs.")
    p_mut.add_argument("--root", type=Path, default=Path("."))
    p_mut.add_argument("--src", type=Path, required=True, help="Target Python module under test.")
    p_mut.add_argument("--tests", type=Path, required=True, help="Unittest or pytest file/directory.")
    p_mut.add_argument("--runner", choices=("unittest", "pytest"), default="unittest")
    p_mut.add_argument("--max-mutants", type=int, default=30)
    p_mut.add_argument("--min-kill-rate", type=float, default=None, help="Minimum kill rate in [0.0, 1.0].")
    p_mut.add_argument("--format", choices=("text", "json", "markdown", "github", "sarif"), default="text")
    p_mut.add_argument("--html", type=Path, default=None)

    p_demo = sub.add_parser("demo", help="Run side-by-side experiment comparing weak AI-style tests vs strong tests.")
    p_demo.add_argument("--html", type=Path, default=None)

    args = parser.parse_args(argv)

    if args.command == "check":
        report = analyze_paths(args.paths)
        return _emit(report, args.format, args.html)

    if args.command == "diff":
        if args.git_ref:
            findings = diff_git_revision(args.repo_root, git_ref=args.git_ref)
        elif args.old_file is not None and args.new_file is not None:
            findings = diff_test_files(args.old_file, args.new_file)
        else:
            parser.error("Provide <old_file> <new_file> or --git-ref <rev>.")
        rep = TestTruthReport(
            scanned_files=2,
            scanned_tests=0,
            findings=tuple(findings),
            recommendation="REVIEW_REQUIRED" if findings else "PASS",
        )
        return _emit(rep, args.format, args.html)

    if args.command == "mutate":
        if not args.src.is_file():
            p_mut.error(f"--src must point to an existing file (got {args.src})")
        if not args.tests.exists():
            p_mut.error(f"--tests path does not exist (got {args.tests})")
        if args.max_mutants < 1:
            p_mut.error(f"--max-mutants must be a positive integer (got {args.max_mutants})")
        if args.min_kill_rate is not None and (
            not math.isfinite(args.min_kill_rate) or not (0.0 <= args.min_kill_rate <= 1.0)
        ):
            p_mut.error(f"--min-kill-rate must be a finite float in [0.0, 1.0] (got {args.min_kill_rate})")

        m_rep = run_mutation_verification(
            args.root,
            args.src,
            args.tests,
            max_mutants=args.max_mutants,
            runner=args.runner,
        )
        rep = TestTruthReport(
            scanned_files=1,
            scanned_tests=0,
            mutation_report=m_rep,
            recommendation="REVIEW_REQUIRED" if m_rep.survived_mutants else "PASS",
        )
        code = _emit(rep, args.format, args.html)
        if args.min_kill_rate is not None:
            kill_rate = m_rep.mutation_score_pct / 100.0
            return 0 if kill_rate >= args.min_kill_rate else 1
        return code

    if args.command == "demo":
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "refund_service.py"
            t_weak = root / "test_refund_weak.py"
            t_strong = root / "test_refund_strong.py"
            sut.write_text(_DEMO_SUT, encoding="utf-8")
            t_weak.write_text(_DEMO_WEAK_TESTS, encoding="utf-8")
            t_strong.write_text(_DEMO_STRONG_TESTS, encoding="utf-8")

            weak_static = analyze_paths([t_weak])
            weak_mut = run_mutation_verification(root, sut, t_weak, max_mutants=20)
            weak_rep = TestTruthReport(
                scanned_files=weak_static.scanned_files,
                scanned_tests=weak_static.scanned_tests,
                findings=weak_static.findings,
                mutation_report=weak_mut,
                recommendation="REVIEW_REQUIRED",
            )

            strong_static = analyze_paths([t_strong])
            strong_mut = run_mutation_verification(root, sut, t_strong, max_mutants=20)
            strong_rep = TestTruthReport(
                scanned_files=strong_static.scanned_files,
                scanned_tests=strong_static.scanned_tests,
                findings=strong_static.findings,
                mutation_report=strong_mut,
                recommendation="PASS" if strong_mut.survived_mutants == 0 else "REVIEW_REQUIRED",
            )

        print("=== TestTruth Demo: Passing Tests != Bug-Catching Tests ===")
        print("--- Weak AI-Style Tests (unittest PASSED 2/2) ---")
        print(format_text_report(weak_rep))
        print()
        print("--- Strong Business-State Tests (unittest PASSED 2/2) ---")
        print(format_text_report(strong_rep))
        if args.html is not None:
            args.html.write_text(
                render_testtruth_html(weak_rep, comparison_weak_vs_strong=(weak_rep, strong_rep)),
                encoding="utf-8",
            )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
