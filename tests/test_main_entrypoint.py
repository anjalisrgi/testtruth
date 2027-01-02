"""Regression tests for ``python -m testtruth`` and console CLI parity."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SRC_DIR)

from testtruth._version import __version__
from testtruth.cli import main


def _run_module(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing}" if existing else SRC_DIR
    return subprocess.run(
        [sys.executable, "-m", "testtruth", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


class TestMainEntryPoint(unittest.TestCase):
    def test_help_lists_supported_commands(self) -> None:
        res = _run_module("--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        for cmd in ("check", "diff", "mutate", "demo"):
            self.assertIn(cmd, res.stdout)

    def test_version_matches_package_version(self) -> None:
        res = _run_module("--version")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), f"testtruth {__version__}")

    def test_missing_or_invalid_arguments_exit_2(self) -> None:
        self.assertEqual(_run_module().returncode, 2)
        bad = _run_module("nonexistent-command")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("invalid choice", bad.stderr)

    def test_check_command_matches_cli_main_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            strong = root / "test_strong.py"
            strong.write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(1 + 1, 2)\n",
                encoding="utf-8",
            )
            weak = root / "test_weak.py"
            weak.write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_bad(self):\n"
                "        assert True\n",
                encoding="utf-8",
            )

            for path, expected_rc in ((strong, 0), (weak, 1)):
                with self.subTest(path=path.name):
                    mod_res = _run_module("check", str(path), "--format", "json")
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        cli_rc = main(["check", str(path), "--format", "json"])
                    self.assertEqual(mod_res.returncode, expected_rc, mod_res.stderr)
                    self.assertEqual(cli_rc, expected_rc)
                    self.assertEqual(mod_res.stdout.strip(), buf.getvalue().strip())

    def test_demo_and_invalid_max_mutants(self) -> None:
        demo = _run_module("demo")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("TestTruth Demo", demo.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sut = root / "sut.py"
            tests = root / "test_sut.py"
            sut.write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
            tests.write_text(
                "import unittest\nfrom sut import f\n"
                "class T(unittest.TestCase):\n"
                "    def test_f(self):\n        self.assertEqual(f(1), 2)\n",
                encoding="utf-8",
            )
            bad_mut = _run_module(
                "mutate", "--root", str(root), "--src", str(sut), "--tests", str(tests), "--max-mutants", "0"
            )
            self.assertEqual(bad_mut.returncode, 2)
            self.assertIn("--max-mutants", bad_mut.stderr)


if __name__ == "__main__":
    unittest.main()
