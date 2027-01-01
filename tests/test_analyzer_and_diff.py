"""Unit tests for TestTruth AST analyzer, suppressions, and diff assertion weakening."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from testtruth.analyzer import analyze_source
from testtruth.diff_check import diff_test_sources

WEAK_SAMPLE = '''
from unittest.mock import patch

def test_missing():
    x = 1 + 2

def test_weak_not_none():
    res = {"amount": 1}
    assert res is not None

def test_vacuous():
    assert True

@patch("mod.a")
@patch("mod.b")
@patch("mod.c")
def test_overmocked(a, b, c):
    x = 1
    assert x == 1

def test_skip():
    import pytest
    pytest.skip("flaky")

def test_swallowed():
    try:
        1 / 0
    except Exception:
        pass
    assert True

def test_clone_one():
    val = 42
    assert val == 42

def test_clone_two():
    val = 42
    assert val == 42
'''


class TestAnalyzerAndDiff(unittest.TestCase):
    def test_assert_equal_identical_names(self):
        code = """
def test_compare(self):
    self.assertEqual(value, value)
    self.assertEqual(value, value, "message")
    self.assertEqual(value, expected)
    self.assertEqual(next(it), next(it))
    self.assertNotEqual(value, value)
"""
        _, findings, _ = analyze_source(code)
        self.assertEqual([f.line for f in findings if f.code == "TT003"], [3, 4])

    def test_only_checks_nonempty_or_rendered_text(self) -> None:
        code = '''
def test_size():
    assert len(rows) > 0

def test_response():
    assert "ok" in str(response).lower()
    assert "200" in repr(response)
'''
        _, findings, _ = analyze_source(code)
        self.assertEqual([(f.code, f.line) for f in findings], [("TT002", 3), ("TT002", 6), ("TT002", 7)])

    def test_deliberate_size_and_content_checks(self) -> None:
        code = '''
def test_size():
    assert len(rows) == 2
    assert len(rows) > 1

def test_content():
    assert len(rows) > 0
    assert rows[0].name == "Ada"

def test_response():
    self.assertEqual(response.status_code, 200)
    assert "ok" in str(response).lower()

def test_text():
    assert "ok" in response.text
    assert repr(response) == "OK"
'''
        _, findings, _ = analyze_source(code)
        self.assertEqual(findings, [])

    def test_intentional_nonempty_smoke_check(self) -> None:
        code = '''
def test_any_result():
    assert len(rows) > 0  # testtruth: ignore[TT002] - any result satisfies the contract
'''
        _, findings, suppressed = analyze_source(code)
        self.assertEqual(findings, [])
        self.assertEqual([f.code for f in suppressed], ["TT002"])

    def test_detects_all_seven_ast_anti_patterns(self) -> None:
        count, findings, _ = analyze_source(WEAK_SAMPLE, "sample.py")
        self.assertEqual(count, 8)
        codes = {f.code for f in findings}
        for expected in ("TT001", "TT002", "TT003", "TT004", "TT005", "TT006", "TT007"):
            self.assertIn(expected, codes)

    def test_explained_suppression_silences_warning_while_unexplained_stays_active(self) -> None:
        code = '''
def test_intentionally_trivial():
    val = compute()
    assert val is not None  # testtruth: ignore[TT002] - deliberate smoke check only

def test_unexplained_ignore():
    val = compute()
    assert val is not None  # testtruth: ignore[TT002]
'''
        _, active, suppressed = analyze_source(code, "sup.py")
        self.assertEqual(len(suppressed), 1)
        self.assertEqual(suppressed[0].test_name, "test_intentionally_trivial")
        self.assertIn("smoke check", suppressed[0].suppressed_reason)
        self.assertTrue(any(f.test_name == "test_unexplained_ignore" for f in active))

    def test_diff_detects_status_code_weakening_and_deleted_assertions(self) -> None:
        before = '''
def test_refund_api():
    resp = call_api()
    assert resp.status_code == 200
    assert resp.amount == 5000
'''
        after = '''
def test_refund_api():
    resp = call_api()
    assert resp.status_code < 500
'''
        diffs = diff_test_sources(before, after, file_path="test_api.py")
        codes = {d.code for d in diffs}
        self.assertIn("TT101", codes)  # 2 assertions -> 1
        self.assertIn("TT102", codes)  # == 200 weakened to < 500

    def test_diff_detects_added_skip_tt103_and_git_ref_diff(self) -> None:
        import subprocess
        import tempfile
        from testtruth.diff_check import diff_git_revision

        before = "def test_ok():\n    x = 1\n    assert x == 1\n"
        after = "import unittest\n@unittest.skip('later')\ndef test_ok():\n    x = 1\n    assert x == 1\n"
        codes = {d.code for d in diff_test_sources(before, after, file_path="test_skip.py")}
        self.assertIn("TT103", codes)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(root), check=True, capture_output=True)
            tf = root / "test_sample.py"
            tf.write_text("def test_v():\n    assert 10 == 10\n", encoding="utf-8")
            subprocess.run(["git", "add", "test_sample.py"], cwd=str(root), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=str(root), check=True, capture_output=True)
            tf.write_text("def test_v():\n    x = 10\n    assert x is not None\n", encoding="utf-8")
            git_findings = diff_git_revision(root, "HEAD")
            self.assertTrue(any(f.code == "TT102" for f in git_findings))


if __name__ == "__main__":
    unittest.main()
