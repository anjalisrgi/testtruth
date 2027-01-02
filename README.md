# testtruth

[![CI](https://github.com/anjalisrgi/testtruth/actions/workflows/ci.yml/badge.svg)](https://github.com/anjalisrgi/testtruth/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Your tests passed. But would they catch a real bug?**

Zero-dependency Python AST semantic test quality analyzer, PR assertion-weakening diff checker, and controlled mutation verifier (`testtruth`).

## Why `testtruth`?

AI coding assistants can generate tests that pass `unittest` / `pytest` cleanly while verifying almost nothing:

```python
def test_refund():
    result = process_refund(5000, 100)
    assert result is not None  # Passes even if refund returns amount=1!
```

Or weaken an existing PR assertion from exact `== 200` to `< 500` so `400`/`404` responses silently pass CI.

`testtruth` detects these quality gaps statically via Python AST, checks before-vs-after diffs for deleted or weakened assertions, and runs isolated controlled bug mutations to show **exact defects that survived**.

## Measured Demo Comparison (`testtruth demo`)

Observed locally on Python 3.12 (`refund_service.py`):

| Test Suite | `unittest` Result | Static Findings | Controlled Mutations Killed | Escaped Defects |
|---|---|---|---|---|
| Weak AI-style suite (`is not None`, `!= "ERROR"`, `assert True`) | **PASSED (2/2)** | `2` High (`TT002`, `TT003`) | **0.00% (`0/10`)** | `10/10` escaped (`payout = order_amount + fee`, `amount -> 1`, boundary flips) |
| Strong business-invariant suite (`== "SUCCESS"`, `== 4900`, bounds) | **PASSED (2/2)** | `0` (`PASS`) | **100.00% (`10/10`)** | `0` escaped |

In [`benchmarks/run_50_test_experiment.py`](benchmarks/run_50_test_experiment.py), a 50-test suite modeled after permissive AI-generated tests passed `unittest` (`50/50`), triggered `55` TestTruth AST findings, and caught only **1 / 12 (`8.33%`)** controlled AST mutations.

## Architecture

```mermaid
flowchart LR
    T["Test Files & PR Diffs"] --> ANA["analyzer.py (TT001-TT007 AST Rules & Explained Suppressions)"]
    T --> DIF["diff_check.py (TT101 Deleted / TT102 Weakened Assertions)"]
    SUT["Target Python Module"] --> MUT["mutator.py (Isolated Temp Copy + Controlled AST Mutants)"]
    ANA --> RPT["reporter.py (Text / Markdown / GitHub Annotations / HTML)"]
    DIF --> RPT
    MUT --> RPT
```

Engineering docs: [Architecture](docs/architecture.md) · [ADRs](docs/design-decisions.md) · [Diagnostic Rules](docs/failure-modes.md) · [Methodology](docs/benchmark-methodology.md) · [Limitations](docs/limitations.md) · [Release Policy](docs/release-policy.md) · [Earlier sample HTML report](docs/testtruth_demo.html) · [Contributing](CONTRIBUTING.md)

## Quick Start

```bash
pip install testtruth

# Or install from GitHub: pip install git+https://github.com/anjalisrgi/testtruth.git

# 1. Inspect existing Python tests for weak/vacuous/skipped/over-mocked assertions
testtruth check tests/ --format markdown

# 2. Catch deleted/weakened assertions or newly added skips against git history or files
testtruth diff baseline/test_api.py candidate/test_api.py --format github
testtruth diff --git-ref HEAD~1 --format markdown

# 3. Verify whether tests actually catch injected bugs in an isolated copy (`unittest` or `pytest`)
testtruth mutate --root . --src src/app/billing.py --tests tests/test_billing.py --runner unittest

# 4. Run the offline side-by-side demonstration + 50-test synthetic experiment
testtruth demo --html testtruth_report.html
python benchmarks/run_50_test_experiment.py
```

## Inline False-Positive Suppression

When a weak check is intentional, require an explicit explanation:

```python
assert result is not None  # testtruth: ignore[TT002] - deliberate import smoke test
```

Unexplained `# testtruth: ignore[...]` tags remain active findings.

## Mutation Outcome & Exit Semantics

Each mutant is classified explicitly as `killed`, `survived`, `timeout`, `invalid_mutant`, or `error`. Only genuine test-detected failures count as `killed`.

- **Clean detection score:** `killed / (killed + survived)` (for example, `8` killed, `1` survivor, `1` timeout reports `88.89%` on `9` valid outcomes and `1` unresolved timeout excluded from the denominator).
- **Zero valid mutants:** Reported as `N/A` in text/Markdown/HTML and `mutation_score_pct: null` with `score_status: "unavailable"` in JSON.
- **Exit code:** `0` only when there are zero high-severity static/diff findings, zero survived mutants, zero unresolved outcomes, and a defined mutation score. Incomplete or unavailable mutation runs exit `1` (`recommendation: "INCOMPLETE"`).
- **Migration note:** Consumers reading `mutation_report.mutation_score_pct` should handle `null` / `None` when `score_status == "unavailable"`. Existing legacy fields remain present.

## GitHub Actions

```yaml
- uses: anjalisrgi/testtruth@v0.1.0
  with:
    paths: tests
    format: github
```

## Tests

```bash
python -X warn_default_encoding -W error::EncodingWarning -W error::ResourceWarning -m unittest discover -s tests -v
```

## License

MIT License — see [LICENSE](LICENSE).
