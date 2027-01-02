# Changelog

## [Unreleased]

### Fixed
- **Explicit mutation outcomes & clean detection score (`mutator.py`, `models.py`, `reporter.py`, `cli.py`)**: distinguish `killed`, `survived`, `timeout`, `invalid_mutant`, and `error` instead of counting timeouts or runner/collection failures as detections.
- Compute clean detection score as `killed / (killed + survived)` when defined; report `N/A` and `score_status="unavailable"` when zero valid mutants exist (exit code `1` with `recommendation="INCOMPLETE"` instead of silently passing `100%`).
- Distinguish `pytest` and `unittest` exit codes (including exit code `5` / `Ran 0 tests` / `unittest.loader._FailedTest`, `unittest` `ERROR:` setup/teardown/runtime/infra errors, `pytest` word-boundary failure matching and all-skipped exit `0` runs, and missing runner), validate `max_mutants=0` (`ValueError`), compile-check mutated source, sanitize reasons, and preserve partial incomplete reports on `KeyboardInterrupt` (with `::warning` GitHub annotation and SARIF `MUTATION_INTERRUPTED`).
- **CI**: add explicit `permissions: contents: read` to `.github/workflows/ci.yml`.
- **Module entry point (`src/testtruth/__main__.py`)**: support `python -m testtruth` matching the `testtruth` console script and exit codes, with regression tests (`tests/test_main_entrypoint.py`).
- **Packaging**: migrate `pyproject.toml` to PEP 639 (`setuptools>=77.0.0`, `license = "MIT"`, `license-files = ["LICENSE"]`, remove deprecated license classifier).

## [0.2.0] - 2026-12-29

### Added
- **Git Revision Diff Checker (`testtruth diff --git-ref HEAD~1`)** & **`TT103`** detection for new unconditional skips/xfails introduced in PR diffs (`diff_check.py`, `cli.py`).
- **`--runner pytest` option** and `-B` bytecode isolation + infinite-loop timeout resilience in `run_mutation_verification()` (`mutator.py`).
- **50-Test Passing vs Bug-Catching Experiment (`benchmarks/run_50_test_experiment.py`)**: reproducible experiment demonstrating 50 passing tests with only 8.33% (`1/12`) controlled mutation detection.

## [0.1.0] - 2026-12-29

### Added
- **Python AST Test Quality Analyzer (`analyzer.py`)**: detects missing assertions (`TT001`), weak existence/shape assertions (`TT002`), vacuous checks (`TT003`), excessive mocking (`TT004`), unexpected skips/xfails (`TT005`), exception swallowing (`TT006`), duplicated test clones (`TT007`), and documented `# testtruth: ignore[...] - reason` suppressions.
- **Diff-Aware Assertion Strength Analyzer (`diff_check.py`)**: detects deleted tests/assertions (`TT101`) and weakened comparisons like `== 200` -> `< 500` (`TT102`).
- **Controlled AST Mutation Verifier (`mutator.py`)**: injects arithmetic, comparison, integer constant, and return-value mutations inside isolated temporary copies and runs `unittest` to expose surviving bugs (`testtruth mutate`).
- **CLI (`testtruth`), GitHub Actions composite action (`action.yml`), and HTML dashboard (`testtruth demo --html`)**.
