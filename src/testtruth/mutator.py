"""Controlled AST mutation verifier checking whether tests catch injected real bugs."""

from __future__ import annotations

import ast
import copy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from testtruth.models import MutantOutcome, MutationReport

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


def run_mutation_verification(
    project_root: Path,
    target_source: Path,
    test_target: Path,
    *,
    max_mutants: int = 30,
    runner: str = "unittest",
) -> MutationReport:
    """Copy ``project_root`` to an isolated temp dir, mutate ``target_source``, and run tests."""
    rel_src = target_source.resolve().relative_to(project_root.resolve())
    rel_test = test_target.resolve().relative_to(project_root.resolve())

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "work"
        shutil.copytree(project_root, work)
        work_src = work / rel_src
        work_test = work / rel_test

        def _run_suite() -> tuple[bool, str]:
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
                    timeout=10,
                )
                return proc.returncode == 0, (proc.stderr or proc.stdout).strip()
            except subprocess.TimeoutExpired:
                return False, "Timeout (mutant induced infinite loop / hang)"

        baseline_ok, base_out = _run_suite()
        if not baseline_ok:
            raise RuntimeError(f"Baseline tests failed before mutation testing:\n{base_out}")

        orig_source = work_src.read_text(encoding="utf-8")
        mutants = _generate_mutated_sources(orig_source, str(rel_src), max_mutants=max_mutants)
        outcomes: list[MutantOutcome] = []

        try:
            for idx, (lineno, kind, orig_line, mut_line, mut_code) in enumerate(mutants, start=1):
                work_src.write_text(mut_code, encoding="utf-8")
                still_passed, _ = _run_suite()
                killed = not still_passed
                outcomes.append(
                    MutantOutcome(
                        mutant_id=f"MUT-{idx:03d}",
                        source_file=str(rel_src),
                        line=lineno,
                        mutation_kind=kind,
                        original_code=orig_line,
                        mutated_code=mut_line,
                        killed=killed,
                        detail="Tests failed cleanly (bug caught)" if killed else "SURVIVED: tests still passed despite injected bug!",
                    )
                )
        finally:
            work_src.write_text(orig_source, encoding="utf-8")

    total = len(outcomes)
    killed_cnt = sum(1 for o in outcomes if o.killed)
    survived = tuple(o for o in outcomes if not o.killed)
    score_pct = round((killed_cnt / total) * 100.0, 2) if total else 100.0
    return MutationReport(
        total_mutants=total,
        killed_mutants=killed_cnt,
        survived_mutants=len(survived),
        mutation_score_pct=score_pct,
        escaped_examples=survived,
        outcomes=tuple(outcomes),
    )
