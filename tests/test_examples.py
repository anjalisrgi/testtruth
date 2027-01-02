"""Smoke tests verifying the documented commands and exit codes under examples/."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import unittest

from testtruth.cli import main

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _run_cli(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(argv)
    return code, buf.getvalue()


class TestExamples(unittest.TestCase):
    def test_weak_and_strong_check_and_diff_exit_codes(self) -> None:
        code, out = _run_cli(["check", str(EXAMPLES_DIR / "test_weak.py")])
        self.assertEqual(code, 1)
        self.assertIn("TT002", out)

        code, out = _run_cli(["check", str(EXAMPLES_DIR / "test_strong.py")])
        self.assertEqual(code, 0)
        self.assertIn("PASS", out)

        code, out = _run_cli(
            ["diff", str(EXAMPLES_DIR / "test_strong.py"), str(EXAMPLES_DIR / "test_weak.py")]
        )
        self.assertEqual(code, 1)
        self.assertIn("TT101", out)

    def test_mutate_markdown_and_sarif_outputs(self) -> None:
        code, md = _run_cli(
            [
                "mutate",
                "--root",
                str(EXAMPLES_DIR),
                "--src",
                str(EXAMPLES_DIR / "pricing.py"),
                "--tests",
                str(EXAMPLES_DIR / "test_weak.py"),
                "--format",
                "markdown",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("## TestTruth Report:", md)

        code, sarif = _run_cli(
            [
                "mutate",
                "--root",
                str(EXAMPLES_DIR),
                "--src",
                str(EXAMPLES_DIR / "pricing.py"),
                "--tests",
                str(EXAMPLES_DIR / "test_strong.py"),
                "--format",
                "sarif",
            ]
        )
        self.assertEqual(code, 1)
        payload = json.loads(sarif)
        self.assertEqual(payload["version"], "2.1.0")
        self.assertEqual(payload["runs"][0]["tool"]["driver"]["name"], "TestTruth")


if __name__ == "__main__":
    unittest.main()
