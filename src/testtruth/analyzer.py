"""Python AST semantic analyzer detecting weak, vacuous, mocked, and duplicated tests."""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from testtruth.models import TestFinding, TestTruthReport

_SUPPRESS_RE = re.compile(
    r"#\s*testtruth:\s*ignore\[([A-Z0-9_,\s]+)\]\s*(?:[-:]\s*(.+))?$",
    re.IGNORECASE,
)


def _extract_suppressions(source: str) -> dict[int, tuple[set[str], str]]:
    """Parse ``# testtruth: ignore[TT002] - explanation`` inline comments by line number."""
    out: dict[int, tuple[set[str], str]] = {}
    for lineno, line in enumerate(source.splitlines(), start=1):
        m = _SUPPRESS_RE.search(line)
        if m:
            codes = {c.strip().upper() for c in m.group(1).split(",") if c.strip()}
            reason = (m.group(2) or "").strip()
            out[lineno] = (codes, reason)
    return out


def _is_const_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant)


def _node_dump(node: ast.AST) -> str:
    return ast.dump(node, annotate_fields=True, include_attributes=False)


def _is_shallow_check(test: ast.expr) -> bool:
    """A useful precondition, but weak as the only evidence for a test."""
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return False

    left, op, right = test.left, test.ops[0], test.comparators[0]
    if isinstance(op, ast.Gt) and isinstance(right, ast.Constant) and right.value == 0:
        call, names = left, ("len",)
    elif isinstance(op, ast.In) and isinstance(left, ast.Constant) and isinstance(left.value, str):
        call, names = right, ("str", "repr")
        if (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr in ("lower", "upper", "casefold")
            and not call.args and not call.keywords
        ):
            call = call.func.value
    else:
        return False
    return (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id in names
        and len(call.args) == 1
        and not call.keywords
    )


def _is_weak_assert(stmt: ast.Assert) -> tuple[bool, str]:
    test = stmt.test
    # Vacuous literal: assert True / assert 1
    if isinstance(test, ast.Constant) and bool(test.value):
        return True, "TT003"
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        left, op, right = test.left, test.ops[0], test.comparators[0]
        if _node_dump(left) == _node_dump(right) and isinstance(op, (ast.Eq, ast.Is, ast.LtE, ast.GtE)):
            return True, "TT003"
        # Weak: assert x is not None
        if isinstance(op, ast.IsNot) and isinstance(right, ast.Constant) and right.value is None:
            return True, "TT002"
        # Weak non-negative length check: assert len(x) >= 0
        if (
            isinstance(op, ast.GtE)
            and isinstance(right, ast.Constant)
            and right.value == 0
            and isinstance(left, ast.Call)
            and isinstance(left.func, ast.Name)
            and left.func.id == "len"
        ):
            return True, "TT002"
        # Overbroad range comparison on status/codes like status_code < 500
        if (
            isinstance(left, ast.Attribute)
            and left.attr == "status_code"
            and isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.NotEq))
        ):
            return True, "TT002"
    # Weak bare truthy or isinstance check
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and test.func.id in ("bool", "isinstance"):
        return True, "TT002"
    return False, ""


def _is_mock_or_skip_decorator(dec: ast.AST) -> tuple[bool, bool, str]:
    """Return ``(is_mock, is_skip, label)`` for a decorator AST node."""
    txt = ast.unparse(dec) if hasattr(ast, "unparse") else ""
    low = txt.lower()
    if "patch" in low:
        return True, False, txt
    if any(k in low for k in ("skip", "xfail")):
        return False, True, txt
    return False, False, txt


def _normalize_body_fingerprint(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Structural AST fingerprint excluding function name and docstring to detect test clones."""
    body = list(func.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    mod = ast.Module(body=body, type_ignores=[])
    return hashlib.sha256(ast.dump(mod, include_attributes=False).encode("utf-8")).hexdigest()[:16]


def analyze_source(source: str, file_path: str = "<string>") -> tuple[int, list[TestFinding], list[TestFinding]]:
    """Inspect one Python test module AST and return ``(test_count, active_findings, suppressed)``."""
    tree = ast.parse(source, filename=file_path)
    suppressions = _extract_suppressions(source)
    active: list[TestFinding] = []
    suppressed: list[TestFinding] = []
    fingerprints: dict[str, str] = {}
    test_count = 0

    def emit(finding: TestFinding) -> None:
        # Check same line or immediately preceding line for explained suppression
        for ln in (finding.line, finding.line - 1):
            sup = suppressions.get(ln)
            if sup and finding.code in sup[0]:
                codes, reason = sup
                if reason:
                    suppressed.append(
                        TestFinding(
                            code=finding.code,
                            severity="suppressed",
                            category=finding.category,
                            file_path=finding.file_path,
                            line=finding.line,
                            test_name=finding.test_name,
                            message=finding.message,
                            suggestion=finding.suggestion,
                            suppressed_reason=reason,
                        )
                    )
                    return
                active.append(
                    TestFinding(
                        code=finding.code,
                        severity=finding.severity,
                        category=finding.category,
                        file_path=finding.file_path,
                        line=finding.line,
                        test_name=finding.test_name,
                        message=f"{finding.message} (suppression missing explanation after '-')",
                        suggestion="Add '- <reason>' after # testtruth: ignore[...].",
                    )
                )
                return
        active.append(finding)

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue
        test_count += 1
        tname = node.name

        fp = _normalize_body_fingerprint(node)
        if fp in fingerprints:
            emit(
                TestFinding(
                    code="TT007",
                    severity="low",
                    category="test_duplication",
                    file_path=file_path,
                    line=node.lineno,
                    test_name=tname,
                    message=f"Test body structurally identical to '{fingerprints[fp]}'",
                    suggestion="Parameterize shared cases instead of duplicating identical test bodies.",
                )
            )
        else:
            fingerprints[fp] = tname

        mock_count = 0
        for dec in node.decorator_list:
            is_mock, is_skip, dec_txt = _is_mock_or_skip_decorator(dec)
            if is_mock:
                mock_count += 1
            if is_skip:
                emit(
                    TestFinding(
                        code="TT005",
                        severity="medium",
                        category="skipped_test",
                        file_path=file_path,
                        line=dec.lineno,
                        test_name=tname,
                        message=f"Skip/xfail decorator disables verification: {dec_txt}",
                        suggestion="Remove unconditional skip or link tracked issue in testtruth suppression.",
                    )
                )

        real_asserts = 0
        weak_asserts = 0
        pending: list[TestFinding] = []

        for sub in ast.walk(node):
            if isinstance(sub, ast.Assert):
                is_weak, kind = _is_weak_assert(sub)
                shallow = _is_shallow_check(sub.test)
                if shallow:
                    is_weak, kind = True, "TT002"
                if is_weak:
                    weak_asserts += 1
                    msg = (
                        "Vacuous assertion (assert True / self-equality) cannot fail"
                        if kind == "TT003"
                        else f"Weak assertion ({ast.unparse(sub)}) verifies shape/truthiness, not business values"
                    )
                    finding = TestFinding(
                        code=kind,
                        severity="high",
                        category="vacuous_assertion" if kind == "TT003" else "weak_assertion",
                        file_path=file_path,
                        line=sub.lineno,
                        test_name=tname,
                        message=msg,
                        suggestion="Assert exact expected business fields (amount, status, state).",
                    )
                    if shallow:
                        pending.append(finding)
                    else:
                        emit(finding)
                else:
                    real_asserts += 1
            elif isinstance(sub, ast.Call):
                call_txt = ast.unparse(sub.func)
                if "MagicMock" in call_txt or "Mock" == call_txt.split(".")[-1] or "monkeypatch.setattr" in call_txt or ".patch" in call_txt:
                    mock_count += 1
                if isinstance(sub.func, ast.Attribute) and sub.func.attr.startswith("assert"):
                    attr = sub.func.attr
                    if attr in ("assertIsNotNone", "assertTrue") and len(sub.args) == 1 and attr == "assertTrue" and isinstance(sub.args[0], ast.Constant) and sub.args[0].value is True:
                        emit(
                            TestFinding(
                                code="TT003",
                                severity="high",
                                category="vacuous_assertion",
                                file_path=file_path,
                                line=sub.lineno,
                                test_name=tname,
                                message="Vacuous self.assertTrue(True) cannot fail",
                            )
                        )
                        weak_asserts += 1
                    elif (
                        attr == "assertEqual"
                        and len(sub.args) in (2, 3)
                        and isinstance(sub.args[0], ast.Name)
                        and isinstance(sub.args[1], ast.Name)
                        and sub.args[0].id == sub.args[1].id
                    ):
                        emit(
                            TestFinding(
                                code="TT003",
                                severity="high",
                                category="vacuous_assertion",
                                file_path=file_path,
                                line=sub.lineno,
                                test_name=tname,
                                message="assertEqual compares the same variable to itself",
                            )
                        )
                        weak_asserts += 1
                    elif attr in ("assertIsNotNone", "assertIsInstance"):
                        emit(
                            TestFinding(
                                code="TT002",
                                severity="high",
                                category="weak_assertion",
                                file_path=file_path,
                                line=sub.lineno,
                                test_name=tname,
                                message=f"Weak assertion self.{attr}(...) does not verify domain values",
                                suggestion="Assert exact expected return/state values.",
                            )
                        )
                        weak_asserts += 1
                    else:
                        real_asserts += 1
                elif "pytest.raises" in call_txt or "assertRaises" in call_txt:
                    real_asserts += 1
                elif "pytest.skip" in call_txt or "skipTest" in call_txt:
                    emit(
                        TestFinding(
                            code="TT005",
                            severity="medium",
                            category="skipped_test",
                            file_path=file_path,
                            line=sub.lineno,
                            test_name=tname,
                            message=f"Runtime skip ({call_txt}) bypasses test execution",
                        )
                    )
            elif isinstance(sub, ast.ExceptHandler):
                body_is_noop = all(
                    isinstance(st, (ast.Pass, ast.Continue))
                    or (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant))
                    for st in sub.body
                )
                is_broad = sub.type is None or (
                    isinstance(sub.type, ast.Name) and sub.type.id in ("Exception", "BaseException")
                )
                if body_is_noop or is_broad:
                    emit(
                        TestFinding(
                            code="TT006",
                            severity="high",
                            category="exception_swallowing",
                            file_path=file_path,
                            line=sub.lineno,
                            test_name=tname,
                            message="Broad or silent exception handler can swallow real failures",
                            suggestion="Assert specific expected exceptions with pytest.raises / assertRaises.",
                        )
                    )

        # A later assertion may check the actual elements or response fields.
        if real_asserts == 0:
            for finding in pending:
                emit(finding)

        if real_asserts == 0 and weak_asserts == 0:
            emit(
                TestFinding(
                    code="TT001",
                    severity="high",
                    category="missing_assertions",
                    file_path=file_path,
                    line=node.lineno,
                    test_name=tname,
                    message="Test performs zero assertions (passes unconditionally unless exception raised)",
                    suggestion="Assert output fields and resulting state.",
                )
            )

        if mock_count >= 3 and real_asserts <= 1:
            emit(
                TestFinding(
                    code="TT004",
                    severity="medium",
                    category="excessive_mocking",
                    file_path=file_path,
                    line=node.lineno,
                    test_name=tname,
                    message=f"Excessive mocking ({mock_count} mocks/patches for {real_asserts} strong assertions)",
                    suggestion="Test real domain behavior and assert state instead of over-mocking.",
                )
            )

    return test_count, active, suppressed


def analyze_paths(paths: list[Path]) -> TestTruthReport:
    """Analyze Python test files and directories under ``paths``."""
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files.extend(sorted(p.rglob("test_*.py")))
        elif p.is_file():
            files.append(p)

    all_findings: list[TestFinding] = []
    all_suppressed: list[TestFinding] = []
    total_tests = 0

    for fp in files:
        src = fp.read_text(encoding="utf-8")
        cnt, act, sup = analyze_source(src, str(fp))
        total_tests += cnt
        all_findings.extend(act)
        all_suppressed.extend(sup)

    rec = "REVIEW_REQUIRED" if any(f.severity == "high" for f in all_findings) else "PASS"
    return TestTruthReport(
        scanned_files=len(files),
        scanned_tests=total_tests,
        findings=tuple(all_findings),
        suppressed_findings=tuple(all_suppressed),
        recommendation=rec,
    )
