"""Controlled AST mutation verifier checking whether tests catch injected real bugs."""

from __future__ import annotations

import ast
import copy
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from testtruth.models import (
    OUTCOME_ERROR,
    OUTCOME_INVALID_MUTANT,
    OUTCOME_KILLED,
    OUTCOME_SURVIVED,
    OUTCOME_TIMEOUT,
    MutantOutcome,
    MutationReport,
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_RAN_NONZERO_RE = re.compile(r"\bran\s+([1-9]\d*)\s+test")
_RAN_ZERO_RE = re.compile(r"\bran\s+0\s+tests?\b")
_UNITTEST_SKIPPED_RE = re.compile(r"\bskipped=(\d+)\b")
_UNITTEST_FAILURES_RE = re.compile(r"\bfailures=([1-9]\d*)\b")
_UNITTEST_ERRORS_RE = re.compile(r"\berrors=([1-9]\d*)\b")
_PYTEST_FAILED_RE = re.compile(r"\b([1-9]\d*)\s+failed\b")
_PYTEST_PASSED_RE = re.compile(r"\b([1-9]\d*)\s+passed\b")
_PYTEST_SKIPPED_RE = re.compile(r"\b([1-9]\d*)\s+skipped\b")
_PYTEST_ERRORS_RE = re.compile(r"\b([1-9]\d*)\s+errors?\b")
_SETUP_TEARDOWN_RE = re.compile(
    r"(?:^|\n)\s*error:\s*(?:setup|teardown)(?:class|module)?\b"
    r"|\bin\s+(?:setup|teardown)(?:class|module)?\b"
    r"|\berror\s+at\s+(?:setup|teardown)\s+of\b",
)
_INFRA_DEP_RE = re.compile(
    r"\b(?:modulenotfounderror|importerror|oserror|filenotfounderror|permissionerror"
    r"|connectionerror|memoryerror|systemerror|timeouterror|nameerror|unboundlocalerror"
    r"|runtimeerror)\s*:",
)
_REASON_PRIORITY = (
    "syntaxerror",
    "indentationerror",
    "no module named",
    "error collecting",
    "collection error",
    "error at setup of",
    "error at teardown of",
    "unittest.loader._failedtest",
    "setupclass",
    "teardownclass",
    "setupmodule",
    "teardownmodule",
    "modulenotfounderror",
    "importerror",
    "oserror",
    "filenotfounderror",
    "permissionerror",
    "connectionerror",
    "assertionerror",
    "failed (",
    "fail:",
    "error:",
    "failed",
)


def _sanitize_reason(text: str, *, fallback: str, max_len: int = 220) -> str:
    """Extract one concise, control-char-free diagnostic line for reporting."""
    cleaned = _ANSI_RE.sub("", text or "")
    lines = [re.sub(r"\s+", " ", line).strip() for line in cleaned.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return fallback
    chosen = ""
    for line in lines:
        low = line.lower()
        if any(token in low for token in _REASON_PRIORITY):
            chosen = line
            break
    if not chosen:
        chosen = lines[-1]
    if len(chosen) > max_len:
        chosen = chosen[: max_len - 3].rstrip() + "..."
    return chosen


def _classify_runner_outcome(
    runner: str,
    returncode: int | None,
    output: str,
) -> tuple[str, str]:
    """Classify subprocess exit code and output into explicit mutation outcomes."""
    low = (output or "").lower()
    reason = _sanitize_reason(output, fallback=f"{runner} exited with code {returncode}")

    if returncode is None:
        return OUTCOME_ERROR, reason
    if returncode < 0:
        return OUTCOME_ERROR, f"{runner} terminated by signal {-returncode}: {reason}"

    if runner == "pytest":
        if returncode == 0:
            if "no tests ran" in low:
                return OUTCOME_ERROR, "No tests collected by pytest"
            if _PYTEST_SKIPPED_RE.search(low) and not _PYTEST_PASSED_RE.search(low):
                return OUTCOME_ERROR, "All pytest tests were skipped"
            return OUTCOME_SURVIVED, "SURVIVED: tests still passed despite injected bug!"
        if returncode == 1:
            if "no module named pytest" in low:
                return OUTCOME_ERROR, "pytest runner is not installed"
            if "error collecting" in low or "collection error" in low:
                if "syntaxerror" in low or "indentationerror" in low:
                    return OUTCOME_INVALID_MUTANT, reason
                return OUTCOME_ERROR, f"pytest collection error: {reason}"
            if "syntaxerror" in low or "indentationerror" in low:
                return OUTCOME_INVALID_MUTANT, reason
            if _SETUP_TEARDOWN_RE.search(low):
                return OUTCOME_ERROR, f"pytest setup/teardown error: {reason}"
            if _PYTEST_ERRORS_RE.search(low) and not _PYTEST_FAILED_RE.search(low):
                return OUTCOME_ERROR, f"pytest runtime/fixture error: {reason}"
            if _INFRA_DEP_RE.search(low) and "assertionerror" not in low:
                return OUTCOME_ERROR, f"pytest infrastructure/dependency error: {reason}"
            if _PYTEST_FAILED_RE.search(low) or "assertionerror" in low:
                return OUTCOME_KILLED, reason
            return OUTCOME_ERROR, f"Unknown pytest failure (exit 1): {reason}"
        if returncode == 2:
            if "syntaxerror" in low or "indentationerror" in low:
                return OUTCOME_INVALID_MUTANT, reason
            if "interrupted" in low:
                return OUTCOME_ERROR, f"pytest interrupted (exit 2): {reason}"
            return OUTCOME_ERROR, f"pytest collection/import error (exit 2): {reason}"
        if returncode == 3:
            return OUTCOME_ERROR, f"pytest internal error (exit 3): {reason}"
        if returncode == 4:
            return OUTCOME_ERROR, f"pytest usage error (exit 4): {reason}"
        if returncode == 5:
            return OUTCOME_ERROR, "No tests collected by pytest (exit 5)"
        return OUTCOME_ERROR, f"Unexpected pytest exit code {returncode}: {reason}"

    # unittest exit code handling
    if returncode == 0:
        if _RAN_ZERO_RE.search(low):
            return OUTCOME_ERROR, "No tests collected by unittest"
        ran_match = _RAN_NONZERO_RE.search(low)
        skip_match = _UNITTEST_SKIPPED_RE.search(low)
        if ran_match and skip_match and int(skip_match.group(1)) >= int(ran_match.group(1)):
            return OUTCOME_ERROR, "All unittest tests were skipped"
        return OUTCOME_SURVIVED, "SURVIVED: tests still passed despite injected bug!"
    if returncode == 5:
        return OUTCOME_ERROR, "No tests collected by unittest (exit 5)"
    if returncode == 1:
        if "no module named unittest" in low:
            return OUTCOME_ERROR, "unittest runner is unavailable"
        if "syntaxerror" in low or "indentationerror" in low:
            return OUTCOME_INVALID_MUTANT, reason
        if (
            "unittest.loader._failedtest" in low
            or "importerror: failed to import test module" in low
        ):
            return OUTCOME_ERROR, f"unittest collection/import error: {reason}"
        if _RAN_ZERO_RE.search(low):
            return OUTCOME_ERROR, f"No tests executed by unittest: {reason}"
        if _SETUP_TEARDOWN_RE.search(low) and not _UNITTEST_FAILURES_RE.search(low):
            return OUTCOME_ERROR, f"unittest setup/teardown error: {reason}"
        if _UNITTEST_ERRORS_RE.search(low) and not _UNITTEST_FAILURES_RE.search(low):
            return OUTCOME_ERROR, f"unittest runtime/infrastructure error: {reason}"
        if _INFRA_DEP_RE.search(low) and not _UNITTEST_FAILURES_RE.search(low) and "assertionerror" not in low:
            return OUTCOME_ERROR, f"unittest infrastructure/dependency error: {reason}"
        has_assertion_failure = bool(
            _UNITTEST_FAILURES_RE.search(low)
            or "assertionerror" in low
            or low.startswith("fail:")
            or "\nfail:" in low
        )
        if _RAN_NONZERO_RE.search(low) and has_assertion_failure:
            return OUTCOME_KILLED, reason
        return OUTCOME_ERROR, f"Unknown unittest failure (exit 1): {reason}"
    return OUTCOME_ERROR, f"Unexpected unittest exit code {returncode}: {reason}"


def _outcome_detail(status: str, reason: str) -> str:
    if status == OUTCOME_KILLED:
        return f"Tests failed cleanly (bug caught): {reason}"
    if status == OUTCOME_SURVIVED:
        return "SURVIVED: tests still passed despite injected bug!"
    if status == OUTCOME_TIMEOUT:
        return f"TIMEOUT (unresolved): {reason}"
    if status == OUTCOME_INVALID_MUTANT:
        return f"INVALID_MUTANT (excluded): {reason}"
    return f"ERROR (unresolved): {reason}"

_BINOP_SWAPS: tuple[tuple[type[ast.operator], type[ast.operator], str], ...] = (
    (ast.Add, ast.Sub, "+ -> -"),
    (ast.Sub, ast.Add, "- -> +"),
    (ast.Mult, ast.FloorDiv, "* -> //"),
)

_BOOLOP_SWAPS: tuple[tuple[type[ast.boolop], type[ast.boolop], str], ...] = (
    (ast.And, ast.Or, "and -> or"),
    (ast.Or, ast.And, "or -> and"),
)

_CMPOP_SWAPS: tuple[tuple[type[ast.cmpop], type[ast.cmpop], str], ...] = (
    (ast.Eq, ast.NotEq, "== -> !="),
    (ast.NotEq, ast.Eq, "!= -> =="),
    (ast.Lt, ast.LtE, "< -> <="),
    (ast.LtE, ast.Lt, "<= -> <"),
    (ast.Gt, ast.GtE, "> -> >="),
    (ast.GtE, ast.Gt, ">= -> >"),
)


def _generate_mutated_sources(source: str, filename: str, max_mutants: int) -> list[tuple[int, str, str, str, str]]:
    """Return ``[(lineno, kind, orig_line, mutated_line, full_mutated_source), ...]``."""
    tree = ast.parse(source, filename=filename)
    lines = source.splitlines()
    mutants: list[tuple[int, str, str, str, str]] = []

    for node in ast.walk(tree):
        if len(mutants) >= max_mutants:
            break
        lineno = getattr(node, "lineno", 0)
        if not lineno or lineno > len(lines):
            continue
        orig_line = lines[lineno - 1].strip()

        if isinstance(node, ast.BinOp):
            for src_t, dst_t, label in _BINOP_SWAPS:
                if isinstance(node.op, src_t):
                    mut_tree = copy.deepcopy(tree)
                    for cand in ast.walk(mut_tree):
                        if isinstance(cand, ast.BinOp) and getattr(cand, "lineno", 0) == lineno and getattr(cand, "col_offset", -1) == node.col_offset:
                            cand.op = dst_t()
                            break
                    ast.fix_missing_locations(mut_tree)
                    mut_src = ast.unparse(mut_tree) + "\n"
                    mutants.append((lineno, f"binop ({label})", orig_line, mut_src.splitlines()[lineno - 1].strip() if lineno <= len(mut_src.splitlines()) else label, mut_src))
                    break

        elif isinstance(node, ast.BoolOp):
            for src_t, dst_t, label in _BOOLOP_SWAPS:
                if isinstance(node.op, src_t):
                    mut_tree = copy.deepcopy(tree)
                    for cand in ast.walk(mut_tree):
                        if isinstance(cand, ast.BoolOp) and getattr(cand, "lineno", 0) == lineno and getattr(cand, "col_offset", -1) == node.col_offset:
                            cand.op = dst_t()
                            break
                    ast.fix_missing_locations(mut_tree)
                    mut_src = ast.unparse(mut_tree) + "\n"
                    mutants.append((lineno, f"boolop ({label})", orig_line, label, mut_src))
                    break

        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            mut_tree = copy.deepcopy(tree)

            class _DropNot(ast.NodeTransformer):
                def __init__(self, target_lineno: int, target_col: int) -> None:
                    self.target_lineno = target_lineno
                    self.target_col = target_col

                def visit_UnaryOp(self, cand: ast.UnaryOp) -> ast.expr:
                    self.generic_visit(cand)
                    if (
                        isinstance(cand.op, ast.Not)
                        and getattr(cand, "lineno", 0) == self.target_lineno
                        and getattr(cand, "col_offset", -1) == self.target_col
                    ):
                        return cand.operand
                    return cand

            mut_tree = _DropNot(lineno, node.col_offset).visit(mut_tree)
            ast.fix_missing_locations(mut_tree)
            mut_src = ast.unparse(mut_tree) + "\n"
            mutants.append((lineno, "unaryop (not x -> x)", orig_line, "not x -> x", mut_src))

        elif isinstance(node, ast.Compare) and len(node.ops) == 1:
            for src_t, dst_t, label in _CMPOP_SWAPS:
                if isinstance(node.ops[0], src_t):
                    mut_tree = copy.deepcopy(tree)
                    for cand in ast.walk(mut_tree):
                        if isinstance(cand, ast.Compare) and len(cand.ops) == 1 and getattr(cand, "lineno", 0) == lineno and getattr(cand, "col_offset", -1) == node.col_offset:
                            cand.ops[0] = dst_t()
                            break
                    ast.fix_missing_locations(mut_tree)
                    mut_src = ast.unparse(mut_tree) + "\n"
                    mutants.append((lineno, f"compare ({label})", orig_line, label, mut_src))
                    break

        elif isinstance(node, ast.Constant) and type(node.value) in (bool, int):
            # bool is a subclass of int: preserve the literal type.
            if isinstance(node.value, bool):
                new_val = not node.value
            else:
                new_val = 0 if node.value == 1 else 1
            mut_tree = copy.deepcopy(tree)
            for cand in ast.walk(mut_tree):
                if isinstance(cand, ast.Constant) and type(cand.value) is type(node.value) and cand.value == node.value and getattr(cand, "lineno", 0) == lineno and getattr(cand, "col_offset", -1) == node.col_offset:
                    cand.value = new_val
                    break
            ast.fix_missing_locations(mut_tree)
            mut_src = ast.unparse(mut_tree) + "\n"
            mutants.append((lineno, f"const ({node.value} -> {new_val})", orig_line, f"{node.value} -> {new_val}", mut_src))

        elif isinstance(node, ast.Return) and node.value is not None:
            # Skip returning constant None unless returning non-None expression
            if isinstance(node.value, ast.Constant) and node.value.value is None:
                continue
            # Also generate numeric zero/empty corruption when returning a dict/object call
            if isinstance(node.value, ast.Dict):
                for idx, (k, _v) in enumerate(zip(node.value.keys, node.value.values, strict=False)):
                    if isinstance(k, ast.Constant) and isinstance(k.value, str) and "amount" in k.value.lower():
                        mut_tree = copy.deepcopy(tree)
                        for cand in ast.walk(mut_tree):
                            if isinstance(cand, ast.Return) and isinstance(cand.value, ast.Dict) and getattr(cand, "lineno", 0) == lineno:
                                cand.value.values[idx] = ast.Constant(value=1)
                                break
                        ast.fix_missing_locations(mut_tree)
                        mut_src = ast.unparse(mut_tree) + "\n"
                        mutants.append((lineno, f"return_amount ({k.value} -> 1)", orig_line, f"{k.value}: 1", mut_src))
                        break

    return mutants[:max_mutants]


def _build_mutation_report(
    outcomes: list[MutantOutcome],
    *,
    runner: str,
    interrupted: bool,
) -> MutationReport:
    killed_cnt = sum(1 for o in outcomes if o.status == OUTCOME_KILLED)
    survived = tuple(o for o in outcomes if o.status == OUTCOME_SURVIVED)
    timeout_cnt = sum(1 for o in outcomes if o.status == OUTCOME_TIMEOUT)
    invalid_cnt = sum(1 for o in outcomes if o.status == OUTCOME_INVALID_MUTANT)
    error_cnt = sum(1 for o in outcomes if o.status == OUTCOME_ERROR)
    unresolved = tuple(
        o for o in outcomes if o.status not in (OUTCOME_KILLED, OUTCOME_SURVIVED)
    )
    valid_cnt = killed_cnt + len(survived)
    excluded_cnt = len(unresolved)
    score_status = "available" if valid_cnt > 0 else "unavailable"
    score_pct = round((killed_cnt / valid_cnt) * 100.0, 2) if valid_cnt > 0 else None
    complete = (excluded_cnt == 0) and (not interrupted)
    return MutationReport(
        total_mutants=len(outcomes),
        killed_mutants=killed_cnt,
        survived_mutants=len(survived),
        mutation_score_pct=score_pct,
        escaped_examples=survived,
        outcomes=tuple(outcomes),
        timeout_mutants=timeout_cnt,
        invalid_mutants=invalid_cnt,
        error_mutants=error_cnt,
        valid_mutants=valid_cnt,
        excluded_mutants=excluded_cnt,
        score_status=score_status,
        complete=complete,
        interrupted=interrupted,
        unresolved_outcomes=unresolved,
        runner=runner,
    )


def run_mutation_verification(
    project_root: Path,
    target_source: Path,
    test_target: Path,
    *,
    max_mutants: int = 30,
    runner: str = "unittest",
    timeout_seconds: float = 10.0,
) -> MutationReport:
    """Copy ``project_root`` to an isolated temp dir, mutate ``target_source``, and run tests."""
    if runner not in ("unittest", "pytest"):
        raise ValueError(f"Unsupported runner: {runner!r} (expected 'unittest' or 'pytest')")
    if isinstance(max_mutants, bool) or not isinstance(max_mutants, int) or max_mutants < 1:
        raise ValueError(f"max_mutants must be a positive integer (got {max_mutants!r})")
    if not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError(f"timeout_seconds must be a positive finite number (got {timeout_seconds!r})")

    rel_src = target_source.resolve().relative_to(project_root.resolve())
    rel_test = test_target.resolve().relative_to(project_root.resolve())

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "work"
        shutil.copytree(
            project_root,
            work,
            ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"),
        )
        work_src = work / rel_src
        work_test = work / rel_test

        def _run_suite() -> tuple[str, int | None, str]:
            if runner == "pytest":
                cmd = [sys.executable, "-B", "-m", "pytest", "-q", str(work_test)]
            else:
                cmd = [sys.executable, "-B", "-m", "unittest", str(work_test)]
                if rel_test.is_dir():
                    cmd = [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(work_test)]
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(work),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                return (
                    OUTCOME_TIMEOUT,
                    None,
                    f"Timed out after {timeout_seconds:g}s (mutant did not finish)",
                )
            except FileNotFoundError as exc:
                return OUTCOME_ERROR, None, _sanitize_reason(str(exc), fallback="Runner executable not found")
            except OSError as exc:
                return OUTCOME_ERROR, None, _sanitize_reason(str(exc), fallback="OS error running test suite")

            combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
            status, reason = _classify_runner_outcome(runner, proc.returncode, combined)
            return status, proc.returncode, reason

        base_status, base_rc, base_reason = _run_suite()
        if base_status != OUTCOME_SURVIVED:
            raise RuntimeError(
                f"Baseline tests failed before mutation testing "
                f"[{base_status}, exit={base_rc}]: {base_reason}"
            )

        orig_source = work_src.read_text(encoding="utf-8")
        try:
            mutants = _generate_mutated_sources(orig_source, str(rel_src), max_mutants=max_mutants)
        except SyntaxError as exc:
            raise RuntimeError(
                f"Target source contains invalid Python syntax at line {exc.lineno}: {exc.msg}"
            ) from exc

        outcomes: list[MutantOutcome] = []
        interrupted = False

        try:
            for idx, (lineno, kind, orig_line, mut_line, mut_code) in enumerate(mutants, start=1):
                try:
                    compile(mut_code, str(rel_src), "exec")
                except (SyntaxError, ValueError) as exc:
                    reason = _sanitize_reason(str(exc), fallback="Mutated source failed to compile")
                    outcomes.append(
                        MutantOutcome(
                            mutant_id=f"MUT-{idx:03d}",
                            source_file=str(rel_src),
                            line=lineno,
                            mutation_kind=kind,
                            original_code=orig_line,
                            mutated_code=mut_line,
                            killed=False,
                            status=OUTCOME_INVALID_MUTANT,
                            exit_code=None,
                            reason=reason,
                            detail=_outcome_detail(OUTCOME_INVALID_MUTANT, reason),
                        )
                    )
                    continue

                work_src.write_text(mut_code, encoding="utf-8")
                status, exit_code, reason = _run_suite()
                outcomes.append(
                    MutantOutcome(
                        mutant_id=f"MUT-{idx:03d}",
                        source_file=str(rel_src),
                        line=lineno,
                        mutation_kind=kind,
                        original_code=orig_line,
                        mutated_code=mut_line,
                        killed=(status == OUTCOME_KILLED),
                        status=status,
                        exit_code=exit_code,
                        reason=reason,
                        detail=_outcome_detail(status, reason),
                    )
                )
        except KeyboardInterrupt:
            interrupted = True
        finally:
            work_src.write_text(orig_source, encoding="utf-8")

    return _build_mutation_report(outcomes, runner=runner, interrupted=interrupted)
