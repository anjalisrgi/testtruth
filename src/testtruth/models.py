"""Core data models for TestTruth static, diff, and mutation verification."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

OUTCOME_KILLED = "killed"
OUTCOME_SURVIVED = "survived"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_INVALID_MUTANT = "invalid_mutant"
OUTCOME_ERROR = "error"
VALID_OUTCOME_STATUSES = (
    OUTCOME_KILLED,
    OUTCOME_SURVIVED,
    OUTCOME_TIMEOUT,
    OUTCOME_INVALID_MUTANT,
    OUTCOME_ERROR,
)


@dataclass(frozen=True, slots=True)
class TestFinding:
    """Single static or diff-based test verification finding."""

    code: str
    severity: str  # "high" | "medium" | "low" | "suppressed"
    category: str
    file_path: str
    line: int
    test_name: str
    message: str
    suggestion: str = ""
    suppressed_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class MutantOutcome:
    """Execution result for a single controlled AST bug mutation."""

    mutant_id: str
    source_file: str
    line: int
    mutation_kind: str
    original_code: str
    mutated_code: str
    killed: bool
    detail: str
    status: str = ""
    exit_code: int | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        resolved_status = self.status or (OUTCOME_KILLED if self.killed else OUTCOME_SURVIVED)
        if resolved_status not in VALID_OUTCOME_STATUSES:
            raise ValueError(f"Unsupported mutant outcome status: {resolved_status!r}")
        if resolved_status != OUTCOME_KILLED and self.killed:
            raise ValueError(f"Non-killed status {resolved_status!r} cannot set killed=True")
        if resolved_status == OUTCOME_KILLED and not self.killed:
            raise ValueError("Status 'killed' requires killed=True")
        object.__setattr__(self, "status", resolved_status)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class MutationReport:
    """Aggregated mutation verification scorecard showing escaped and unresolved outcomes."""

    total_mutants: int
    killed_mutants: int
    survived_mutants: int
    mutation_score_pct: float | None
    escaped_examples: tuple[MutantOutcome, ...]
    outcomes: tuple[MutantOutcome, ...]
    timeout_mutants: int = 0
    invalid_mutants: int = 0
    error_mutants: int = 0
    valid_mutants: int = 0
    excluded_mutants: int = 0
    score_status: str = "available"  # "available" | "unavailable"
    complete: bool = True
    interrupted: bool = False
    score_formula: str = "killed / (killed + survived)"
    unresolved_outcomes: tuple[MutantOutcome, ...] = ()
    runner: str = "unittest"

    def __post_init__(self) -> None:
        if self.valid_mutants == 0 and (self.killed_mutants or self.survived_mutants):
            object.__setattr__(self, "valid_mutants", self.killed_mutants + self.survived_mutants)
        if self.excluded_mutants == 0:
            derived_excl = self.timeout_mutants + self.invalid_mutants + self.error_mutants
            if derived_excl:
                object.__setattr__(self, "excluded_mutants", derived_excl)
        if self.valid_mutants == 0 and self.mutation_score_pct is None and self.score_status == "available":
            object.__setattr__(self, "score_status", "unavailable")

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_mutants": self.total_mutants,
            "killed_mutants": self.killed_mutants,
            "survived_mutants": self.survived_mutants,
            "timeout_mutants": self.timeout_mutants,
            "invalid_mutants": self.invalid_mutants,
            "error_mutants": self.error_mutants,
            "valid_mutants": self.valid_mutants,
            "excluded_mutants": self.excluded_mutants,
            "mutation_score_pct": self.mutation_score_pct,
            "score_status": self.score_status,
            "score_formula": self.score_formula,
            "complete": self.complete,
            "interrupted": self.interrupted,
            "runner": self.runner,
            "escaped_examples": [e.to_dict() for e in self.escaped_examples],
            "unresolved_outcomes": [u.to_dict() for u in self.unresolved_outcomes],
            "outcomes": [o.to_dict() for o in self.outcomes],
        }


@dataclass(frozen=True, slots=True)
class TestTruthReport:
    """Combined static quality, diff weakening, and optional mutation report."""

    scanned_files: int
    scanned_tests: int
    findings: tuple[TestFinding, ...] = ()
    suppressed_findings: tuple[TestFinding, ...] = ()
    mutation_report: MutationReport | None = None
    recommendation: str = "PASS"  # "PASS" | "REVIEW_REQUIRED" | "INCOMPLETE"

    @property
    def high_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "high")

    @property
    def medium_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "medium")

    @property
    def low_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "low")

    @property
    def exit_code(self) -> int:
        has_survived = bool(self.mutation_report and self.mutation_report.survived_mutants > 0)
        has_missing_evidence = bool(
            self.mutation_report
            and (
                self.mutation_report.score_status == "unavailable"
                or self.mutation_report.excluded_mutants > 0
                or self.mutation_report.interrupted
            )
        )
        return 1 if (self.high_count > 0 or has_survived or has_missing_evidence) else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned_files": self.scanned_files,
            "scanned_tests": self.scanned_tests,
            "recommendation": self.recommendation,
            "high_count": self.high_count,
            "medium_count": self.medium_count,
            "low_count": self.low_count,
            "findings": [f.to_dict() for f in self.findings],
            "suppressed_findings": [f.to_dict() for f in self.suppressed_findings],
            "mutation_report": self.mutation_report.to_dict() if self.mutation_report else None,
        }
