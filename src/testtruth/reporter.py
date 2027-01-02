"""Terminal, Markdown, GitHub PR annotation, and HTML dashboard formatting for TestTruth."""

from __future__ import annotations

import html
import json
from pathlib import Path
from urllib.parse import quote

from testtruth.models import (
    OUTCOME_ERROR,
    OUTCOME_INVALID_MUTANT,
    OUTCOME_KILLED,
    OUTCOME_SURVIVED,
    OUTCOME_TIMEOUT,
    MutationReport,
    TestTruthReport,
)


def _format_score(m: MutationReport) -> str:
    if m.score_status == "unavailable" or m.mutation_score_pct is None:
        return "N/A"
    return f"{m.mutation_score_pct:.2f}%"


def _completeness_label(m: MutationReport) -> str:
    if m.interrupted:
        return "interrupted"
    if m.score_status == "unavailable":
        return "unavailable"
    return "complete" if m.complete else "incomplete"


def format_text_report(report: TestTruthReport) -> str:
    """Format concise CLI summary of TestTruth findings and mutation survival."""
    lines = [
        f"testtruth [{report.recommendation}]: {report.scanned_files} file(s), "
        f"{report.scanned_tests} test(s) | High={report.high_count} Medium={report.medium_count} "
        f"Low={report.low_count} Suppressed={len(report.suppressed_findings)}",
    ]
    if report.findings:
        lines.append("")
        lines.append("Findings:")
        for f in report.findings:
            lines.append(
                f"  [{f.severity.upper():6s}] {f.code} {f.file_path}:{f.line} ({f.test_name}): {f.message}"
            )
    if report.mutation_report is not None:
        m = report.mutation_report
        lines.append("")
        lines.append(
            f"Mutation Verification: {_format_score(m)} "
            f"({m.killed_mutants}/{m.valid_mutants} valid killed, {m.survived_mutants} survived; "
            f"excluded: {m.excluded_mutants} "
            f"[timeout={m.timeout_mutants}, invalid={m.invalid_mutants}, error={m.error_mutants}]; "
            f"status={_completeness_label(m)})"
        )
        for esc in m.escaped_examples[:10]:
            lines.append(
                f"  [ESCAPED] {esc.mutant_id} {esc.source_file}:{esc.line} "
                f"({esc.mutation_kind}): {esc.original_code} -> {esc.mutated_code}"
            )
        for item in m.unresolved_outcomes[:10]:
            label = item.status.upper()
            lines.append(
                f"  [{label}] {item.mutant_id} {item.source_file}:{item.line} "
                f"({item.mutation_kind}): {item.reason or item.detail}"
            )
    return "\n".join(lines)


def format_markdown_report(report: TestTruthReport) -> str:
    """Format PR-ready Markdown quality & mutation verification summary."""
    has_review = report.high_count > 0 or bool(
        report.mutation_report and report.mutation_report.survived_mutants > 0
    )
    badge = "Review Required" if has_review else ("Incomplete" if report.exit_code != 0 else "Passed")
    lines = [
        f"## TestTruth Report: {badge}",
        "",
        "| Metric | Count | Severity |",
        "|---|---|---|",
        f"| High-severity weak/missing/weakened checks | {report.high_count} | High |",
        f"| Unexpected skips / mocking findings | {report.medium_count} | Medium |",
        f"| Duplicated test logic | {report.low_count} | Low |",
        f"| Documented suppressions | {len(report.suppressed_findings)} | Info |",
    ]
    if report.mutation_report is not None:
        m = report.mutation_report
        sev = (
            "High"
            if m.survived_mutants
            else ("Warning" if (m.score_status == "unavailable" or not m.complete) else "Pass")
        )
        lines.append(
            f"| Controlled mutations (clean score) | {_format_score(m)} "
            f"({m.killed_mutants}/{m.valid_mutants} valid killed, {m.survived_mutants} survived, "
            f"{m.excluded_mutants} excluded; {_completeness_label(m)}) | {sev} |"
        )
        lines.append(
            f"| Excluded mutation outcomes | {m.excluded_mutants} "
            f"(timeout={m.timeout_mutants}, invalid={m.invalid_mutants}, error={m.error_mutants}) | "
            f"{'Warning' if m.excluded_mutants else 'Pass'} |"
        )
    if report.findings:
        lines.extend(["", "### Findings", ""])
        for f in report.findings[:20]:
            lines.append(f"- **{f.code}** (`{f.severity}`) `{f.file_path}:{f.line}` `{f.test_name}` — {f.message}")
    if report.mutation_report and report.mutation_report.escaped_examples:
        lines.extend(["", "### Escaped Bugs (Survived Mutations)", ""])
        for esc in report.mutation_report.escaped_examples[:10]:
            lines.append(f"- `{esc.mutant_id}` `{esc.source_file}:{esc.line}` `{esc.mutation_kind}`: `{esc.original_code}` -> `{esc.mutated_code}`")
    if report.mutation_report and report.mutation_report.unresolved_outcomes:
        lines.extend(["", "### Unresolved Mutants (Excluded from Clean Score)", ""])
        for item in report.mutation_report.unresolved_outcomes[:10]:
            lines.append(
                f"- `{item.mutant_id}` (`{item.status}`) `{item.source_file}:{item.line}` "
                f"`{item.mutation_kind}`: {item.reason or item.detail}"
            )
    return "\n".join(lines)


def format_github_annotations(report: TestTruthReport) -> str:
    """Emit GitHub Actions workflow annotations."""
    lines = []
    for f in report.findings:
        lvl = "error" if f.severity == "high" else ("warning" if f.severity == "medium" else "notice")
        lines.append(f"::{lvl} file={f.file_path},line={f.line}::{f.code} [{f.test_name}] {f.message}")
    if report.mutation_report:
        m = report.mutation_report
        for esc in m.escaped_examples:
            lines.append(
                f"::error file={esc.source_file},line={esc.line}::{esc.mutant_id} "
                f"Survived mutation ({esc.mutation_kind}): {esc.original_code} -> {esc.mutated_code}"
            )
        for item in m.unresolved_outcomes:
            lines.append(
                f"::warning file={item.source_file},line={item.line}::{item.mutant_id} "
                f"{item.status.upper()} ({item.mutation_kind}): {item.reason or item.detail}"
            )
        if m.score_status == "unavailable":
            lines.append(
                "::warning ::No valid mutants evaluated (score=N/A, status=unavailable)."
            )
        if m.interrupted:
            lines.append(
                "::warning ::Mutation run was interrupted before completion (results are partial)."
            )
    return "\n".join(lines) or "testtruth: no findings."


def render_testtruth_html(
    report: TestTruthReport,
    *,
    comparison_weak_vs_strong: tuple[TestTruthReport, TestTruthReport] | None = None,
) -> str:
    """Render standalone offline HTML dashboard for TestTruth findings & escaped bugs."""
    f_rows = "".join(
        f"<tr><td><code>{html.escape(f.code)}</code></td>"
        f"<td><span class='badge {f.severity}'>{html.escape(f.severity.upper())}</span></td>"
        f"<td><code>{html.escape(f.test_name)}</code></td>"
        f"<td>{html.escape(f.message)}</td></tr>"
        for f in report.findings
    ) or "<tr><td colspan='4'>No static/diff findings detected!</td></tr>"

    mut_section = ""
    if report.mutation_report is not None:
        m = report.mutation_report
        badge_map = {
            OUTCOME_KILLED: ("ok", "KILLED"),
            OUTCOME_SURVIVED: ("high", "ESCAPED"),
            OUTCOME_TIMEOUT: ("medium", "TIMEOUT"),
            OUTCOME_INVALID_MUTANT: ("medium", "INVALID"),
            OUTCOME_ERROR: ("medium", "ERROR"),
        }
        m_rows = "".join(
            f"<tr><td><code>{html.escape(o.mutant_id)}</code></td>"
            f"<td>{o.line}</td><td>{html.escape(o.mutation_kind)}</td>"
            f"<td><code>{html.escape(o.original_code)}</code></td>"
            f"<td><span class='badge {badge_map.get(o.status, ('medium', 'ERROR'))[0]}'>"
            f"{badge_map.get(o.status, ('medium', o.status.upper()))[1]}</span></td>"
            f"<td>{html.escape(o.reason or o.detail)}</td></tr>"
            for o in m.outcomes
        )
        mut_section = (
            f"<div class='card'><h2>Controlled Mutation Verification "
            f"({_format_score(m)} · {m.killed_mutants}/{m.valid_mutants} valid killed · "
            f"{m.survived_mutants} escaped · {m.excluded_mutants} excluded · "
            f"{_completeness_label(m)})</h2>"
            "<table><thead><tr><th>Mutant</th><th>Line</th><th>Mutation</th>"
            "<th>Original</th><th>Verdict</th><th>Reason</th></tr></thead>"
            f"<tbody>{m_rows}</tbody></table></div>"
        )

    cmp_section = ""
    if comparison_weak_vs_strong is not None:
        w, s = comparison_weak_vs_strong
        wm = w.mutation_report
        sm = s.mutation_report
        if wm and sm:
            cmp_section = (
                "<div class='card'><h2>AI-Generated Weak Tests vs Business-Invariant Tests</h2>"
                "<table><thead><tr><th>Suite</th><th>Tests Pass Unittest?</th><th>Static Findings</th>"
                "<th>Mutation Score</th><th>Escaped Bugs</th></tr></thead><tbody>"
                f"<tr><td><strong>Weak AI-Style Tests (<code>assert result is not None</code>)</strong></td>"
                f"<td>Yes (all pass!)</td><td>{len(w.findings)} ({w.high_count} high)</td>"
                f"<td>{_format_score(wm)}</td><td>{wm.survived_mutants}/{wm.valid_mutants}</td></tr>"
                f"<tr><td><strong>Strong Business-State Tests</strong></td>"
                f"<td>Yes (all pass!)</td><td>{len(s.findings)} ({s.high_count} high)</td>"
                f"<td>{_format_score(sm)}</td><td>{sm.survived_mutants}/{sm.valid_mutants}</td></tr>"
                "</tbody></table></div>"
            )

    css = (
        "body{font-family:system-ui,-apple-system,sans-serif;margin:2rem;"
        "background:#0f172a;color:#e2e8f0;}"
        ".card{background:#1e293b;border-radius:10px;padding:1.25rem;"
        "border:1px solid #334155;margin-bottom:1.25rem;}"
        "table{width:100%;border-collapse:collapse;margin-top:0.75rem;}"
        "th,td{text-align:left;padding:0.55rem 0.7rem;border-bottom:1px solid #334155;}"
        "th{color:#93c5fd;}"
        ".badge{padding:0.15rem 0.55rem;border-radius:999px;font-weight:600;font-size:0.78rem;}"
        ".ok{background:#14532d;color:#86efac;}"
        ".high{background:#7f1d1d;color:#fca5a5;}"
        ".medium{background:#78350f;color:#fde68a;}"
        ".low{background:#1e3a8a;color:#bfdbfe;}"
    )
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<title>TestTruth · Semantic Test Verification</title>"
        f"<style>{css}</style></head><body>"
        "<h1>TestTruth · Your tests passed. Would they catch a real bug?</h1>"
        f"{cmp_section}"
        "<div class='card'><h2>Static & Semantic Test Findings</h2><table>"
        "<thead><tr><th>Code</th><th>Severity</th><th>Test</th><th>Finding</th></tr></thead>"
        f"<tbody>{f_rows}</tbody></table></div>"
        f"{mut_section}</body></html>\n"
    )

def _sarif_uri(file_path: str) -> str:
    """Return a repository-relative, percent-encoded URI when possible."""
    path = Path(file_path)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(Path.cwd().resolve())
        except ValueError:
            return path.as_uri()
    return quote(path.as_posix())


def format_sarif_report(report: TestTruthReport) -> str:
    """Format TestTruth findings as SARIF 2.1.0."""
    severity_levels = {
        "high": "error",
        "critical": "error",
        "medium": "warning",
        "low": "note",
        "info": "note",
    }

    rules = {}
    results = []

    def add_rule(rule_id: str, description: str) -> None:
        if rule_id not in rules:
            rules[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": description},
            }

    for finding in report.findings:
        add_rule(finding.code, finding.category.replace("_", " "))

        result = {
            "ruleId": finding.code,
            "level": severity_levels.get(finding.severity, "note"),
            "message": {"text": finding.message},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {
                        "uri": _sarif_uri(finding.file_path)
                    },
                    "region": {"startLine": max(1, finding.line)},
                }
            }],
            "properties": {
                "testName": finding.test_name,
                "category": finding.category,
            },
        }

        if finding.suggestion:
            result["properties"]["suggestion"] = finding.suggestion

        results.append(result)

    if report.mutation_report:
        m = report.mutation_report
        rule_map = {
            OUTCOME_SURVIVED: ("MUTATION_SURVIVED", "A mutated implementation survived the test suite", "error"),
            OUTCOME_TIMEOUT: ("MUTATION_TIMEOUT", "A mutated implementation timed out and was excluded from clean score", "warning"),
            OUTCOME_INVALID_MUTANT: ("MUTATION_INVALID", "A mutated implementation was syntactically invalid and excluded", "warning"),
            OUTCOME_ERROR: ("MUTATION_ERROR", "A mutant run hit an infrastructure or collection error and was excluded", "warning"),
        }
        for mutant in m.outcomes:
            if mutant.status == OUTCOME_KILLED:
                continue

            rule_id, rule_desc, level = rule_map.get(mutant.status, rule_map[OUTCOME_ERROR])
            add_rule(rule_id, rule_desc)

            detail_text = (
                f"{mutant.mutant_id} survived mutation ({mutant.mutation_kind}): "
                f"{mutant.original_code} -> {mutant.mutated_code}"
                if mutant.status == OUTCOME_SURVIVED
                else f"{mutant.mutant_id} {mutant.status} ({mutant.mutation_kind}): "
                f"{mutant.reason or mutant.detail}"
            )
            results.append({
                "ruleId": rule_id,
                "level": level,
                "message": {"text": detail_text},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {
                            "uri": _sarif_uri(mutant.source_file)
                        },
                        "region": {"startLine": max(1, mutant.line)},
                    }
                }],
                "properties": {
                    "mutantId": mutant.mutant_id,
                    "mutationKind": mutant.mutation_kind,
                    "status": mutant.status,
                },
            })
        if m.score_status == "unavailable":
            add_rule("MUTATION_UNAVAILABLE", "No valid mutants were evaluated for mutation scoring")
            results.append({
                "ruleId": "MUTATION_UNAVAILABLE",
                "level": "warning",
                "message": {"text": "No valid mutants evaluated; mutation score is unavailable (N/A)."},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {"uri": "."},
                        "region": {"startLine": 1},
                    }
                }],
                "properties": {"scoreStatus": "unavailable"},
            })
        if m.interrupted:
            add_rule("MUTATION_INTERRUPTED", "Mutation execution was interrupted before completion")
            results.append({
                "ruleId": "MUTATION_INTERRUPTED",
                "level": "warning",
                "message": {"text": "Mutation run was interrupted before completion; results are partial."},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {"uri": "."},
                        "region": {"startLine": 1},
                    }
                }],
                "properties": {"interrupted": True, "complete": False},
            })

    run_entry: dict[str, object] = {
        "tool": {
            "driver": {
                "name": "TestTruth",
                "informationUri": "https://github.com/anjalisrgi/testtruth",
                "rules": list(rules.values()),
            }
        },
        "results": results,
    }
    if report.mutation_report is not None:
        m = report.mutation_report
        run_entry["properties"] = {
            "mutationSummary": {
                "mutationScorePct": m.mutation_score_pct,
                "scoreStatus": m.score_status,
                "scoreFormula": m.score_formula,
                "killedMutants": m.killed_mutants,
                "survivedMutants": m.survived_mutants,
                "validMutants": m.valid_mutants,
                "excludedMutants": m.excluded_mutants,
                "timeoutMutants": m.timeout_mutants,
                "invalidMutants": m.invalid_mutants,
                "errorMutants": m.error_mutants,
                "complete": m.complete,
                "interrupted": m.interrupted,
            }
        }

    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [run_entry],
    }

    return json.dumps(sarif, indent=2)
