"""Filename-based cassette suites and per-run usage statistics."""

from collections import Counter
from math import fsum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from .diff import (
    DiffReport,
    detect_loops,
    diff_cassettes,
    normalized_events,
    percent_delta,
)
from .policy import Policy
from .privacy import Redactor, Report
from .schema import Cassette, load_json, sum_costs


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class SuiteResult(_Model):
    filename: str
    status: Literal["passed", "failed", "missing"]
    missing_side: Literal["baseline", "candidate"] | None = None
    report: DiffReport | None = None


class SuiteSummary(_Model):
    total: int
    passed: int
    failed: int
    missing: int
    baseline_cost_usd: float
    candidate_cost_usd: float
    cost_delta_pct: float | None


class SuiteReport(Report):
    passed: bool
    summary: SuiteSummary
    results: list[SuiteResult]

    def _display_fields(self, safe: Redactor) -> dict[str, Any]:
        # Nested DiffReports apply their own output policy during serialization.
        return {
            "results": [
                row.model_copy(update={"filename": safe.text(row.filename)})
                for row in self.results
            ]
        }


def _files(directory: Path) -> dict[str, Path]:
    return {
        p.name: p for p in directory.iterdir() if p.suffix == ".json" and p.is_file()
    }


def _load(path: Path, policy: Policy) -> Cassette:
    try:
        return load_json(path)
    except ValidationError as exc:
        raise ValueError(
            f"Invalid cassette: {Redactor(policy.patterns).text(str(path))}"
        ) from exc


def compare_suite(baseline: Path, candidate: Path, policy: Policy) -> SuiteReport:
    old, new = _files(baseline), _files(candidate)
    filenames = sorted(old.keys() | new.keys())
    if not filenames:
        raise ValueError("No JSON cassettes found in either directory")
    results = []
    old_costs, new_costs = [], []
    for name in filenames:
        if name not in old or name not in new:
            results.append(
                SuiteResult(
                    filename=name,
                    status="missing",
                    missing_side="baseline" if name not in old else "candidate",
                )
            )
            continue
        left, right = _load(old[name], policy), _load(new[name], policy)
        report = diff_cassettes(left, right, policy)
        results.append(
            SuiteResult(
                filename=name,
                status="passed" if report.passed else "failed",
                report=report,
            )
        )
        old_costs.append(left.metadata.total_cost_usd)
        new_costs.append(right.metadata.total_cost_usd)

    counts = Counter(row.status for row in results)
    before, after = sum_costs(old_costs), sum_costs(new_costs)
    summary = SuiteSummary(
        total=len(results),
        passed=counts["passed"],
        failed=counts["failed"],
        missing=counts["missing"],
        baseline_cost_usd=before,
        candidate_cost_usd=after,
        cost_delta_pct=percent_delta(before, after) if old_costs else None,
    )
    return SuiteReport(
        passed=summary.passed == summary.total, summary=summary, results=results
    ).with_policy(policy)


class UsageStats(Report):
    cassettes: int
    calls: int
    average_latency_ms: float
    total_tokens: int
    total_cost_usd: float
    tools: list[tuple[str, int]]
    hotspots: list[tuple[str, str, int]]

    def _display_fields(self, safe: Redactor) -> dict[str, Any]:
        return {
            "tools": [(safe.text(name), count) for name, count in self.tools],
            "hotspots": [
                (safe.text(file), safe.text(tool), count)
                for file, tool, count in self.hotspots
            ],
        }


def collect_stats(path: Path, policy: Policy) -> UsageStats:
    paths = sorted(_files(path).values()) if path.is_dir() else [path]
    if not paths:
        raise ValueError("No JSON cassettes found")
    tools: Counter[str] = Counter()
    tokens = 0
    costs, latencies, hotspots = [], [], []
    for file in paths:
        cassette = _load(file, policy)
        tools.update(event.tool_name for event in cassette.events)
        tokens += cassette.metadata.total_tokens
        costs.append(cassette.metadata.total_cost_usd)
        latencies.append(fsum(event.latency_ms for event in cassette.events))
        for loop in detect_loops(normalized_events(cassette, policy), policy.max_loops):
            hotspots.append((file.name, loop.tool_name, loop.count))
    calls = tools.total()
    return UsageStats(
        cassettes=len(paths),
        calls=calls,
        average_latency_ms=fsum(latencies) / calls if calls else 0.0,
        total_tokens=tokens,
        total_cost_usd=sum_costs(costs),
        tools=tools.most_common(10),
        hotspots=sorted(hotspots, key=lambda row: -row[2]),
    ).with_policy(policy)


class RankedCandidate(_Model):
    candidate: str
    model: str
    passed: bool
    total_cost_usd: float
    cost_delta_pct: float | None
    total_latency_ms: float
    loop_count: int
    failures: list[str]


class Leaderboard(Report):
    baseline: str
    passed: bool
    best_candidate: str | None
    results: list[RankedCandidate]

    def _display_fields(self, safe: Redactor) -> dict[str, Any]:
        return {
            "baseline": safe.text(self.baseline),
            "best_candidate": safe.text(self.best_candidate)
            if self.best_candidate is not None
            else None,
            "results": [
                row.model_copy(
                    update={
                        "candidate": safe.text(row.candidate),
                        "model": safe.text(row.model),
                        "failures": [safe.failure(item) for item in row.failures],
                    }
                )
                for row in self.results
            ],
        }


def compare_many(baseline: Path, candidates: list[Path], policy: Policy) -> Leaderboard:
    """Rank by policy, cost, latency, then path without retaining full traces."""
    if not candidates:
        raise ValueError("Provide at least one candidate cassette")
    reference = _load(baseline, policy)
    rows = []
    for path in candidates:
        candidate = _load(path, policy)
        report = diff_cassettes(reference, candidate, policy)
        rows.append(
            RankedCandidate(
                candidate=str(path),
                model=candidate.metadata.model,
                passed=report.passed,
                total_cost_usd=candidate.metadata.total_cost_usd,
                cost_delta_pct=report.cost_delta_pct,
                total_latency_ms=candidate.total_latency_ms,
                loop_count=len(report.loops_detected),
                failures=report.failures,
            )
        )
    rows.sort(
        key=lambda row: (
            not row.passed,
            row.total_cost_usd,
            row.total_latency_ms,
            row.candidate,
        )
    )
    return Leaderboard(
        baseline=str(baseline),
        passed=all(row.passed for row in rows),
        best_candidate=rows[0].candidate if rows[0].passed else None,
        results=rows,
    ).with_policy(policy)
