"""Interactive comparison of two reviewed cassette snapshots."""

import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path

from prompt_toolkit.utils import get_cwidth

from .cli import _check_output
from .diff import DiffReport, JsonDiff, TimelineCall, _compare_cassettes
from .formatters import _percent
from .policy import load_policy, project_policy
from .privacy import Redactor
from .schema import Cassette, _replace_file
from .workspace_view import pad, printable

FILTERS = {"1": "All", "2": "Failed", "3": "Errors", "4": "Loops", "5": "Cost ↑"}


def terminal_pair(args: list[str]) -> tuple[Path, Path, Path | None] | None:
    """Leave exports, help and other CLI invocations with the subprocess."""
    paths = []
    policy = None
    tokens = iter(args)
    for token in tokens:
        if token == "--":
            paths.extend(tokens)
            break
        if token.startswith("-"):
            flag, sep, value = token.partition("=")
            if not sep:
                value = next(tokens, "")
            if flag == "--policy" and value:
                policy = Path(value)
            elif flag != "--format" or value != "terminal":
                return None
        else:
            paths.append(token)
    if len(paths) == 2:
        return Path(paths[0]), Path(paths[1]), policy
    return None


@dataclass(frozen=True)
class Snapshot:
    path: Path
    label: str
    digest: bytes
    cost: float

    @classmethod
    def read(cls, path: Path, safe: Redactor) -> tuple["Snapshot", Cassette]:
        data = path.read_bytes()
        trace = Cassette.model_validate_json(data)
        return cls(
            path,
            printable(safe.text(str(path))),
            sha256(data).digest(),
            trace.metadata.total_cost_usd,
        ), trace

    def checked_bytes(self) -> bytes:
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("Expected a regular file")
        data = self.path.read_bytes()
        if sha256(data).digest() != self.digest:
            raise ValueError("File changed since review")
        return data


@dataclass(frozen=True)
class Comparison:
    baseline: Snapshot
    candidate: Snapshot
    report: DiffReport
    matches: dict[int, int]
    loops: set[int]

    @classmethod
    def read(
        cls, baseline: Path, candidate: Path, policy: Path | None = None
    ) -> "Comparison":
        rules = load_policy(policy) if policy else project_policy()
        safe = Redactor(rules.patterns)
        old, before = Snapshot.read(baseline, safe)
        new, after = Snapshot.read(candidate, safe)
        report, matches, loops = _compare_cassettes(before, after, rules)
        return cls(old, new, report, matches, loops)

    def promote(self) -> None:
        """Copy only the reviewed candidate, preserving optional and legacy fields."""
        _check_output(self.baseline.path, self.candidate.path)
        data = self.candidate.checked_bytes()
        self.baseline.checked_bytes()
        _replace_file(self.baseline.path, data)


def pairs(view: Comparison, mode: str) -> Iterator[tuple[int | None, int | None]]:
    """Keep both sides of a matched call visible, even when one side failed."""
    errors = {d.candidate_index for d in view.report.error_diffs}
    for j, call in enumerate(view.report.candidate_timeline):
        if (
            mode == "1"
            or (mode == "2" and call.failed)
            or (mode == "3" and j in errors)
            or (mode == "4" and j in view.loops)
        ):
            yield view.matches.get(j), j
    used = set(view.matches.values())
    for i, call in enumerate(view.report.baseline_timeline):
        if i not in used and (mode == "1" or (mode == "2" and call.failed)):
            yield i, None


def wrap(text: str, width: int) -> list[str]:
    """Wrap without dropping terminal-wide characters or interpreting control codes."""
    parts = []
    start = used = 0
    text = printable(text)
    for i, char in enumerate(text):
        size = get_cwidth(char)
        if used + size > width:
            parts.append(text[start:i])
            start, used = i, 0
        used += size
    return [*parts, text[start:]]


def _call(index: int | None, calls: list[TimelineCall]) -> str:
    if index is None:
        return "—"
    call = calls[index]
    return f"#{index + 1} {call.tool_name}  {call.latency_ms:g} ms"


def _value(change: JsonDiff, before: bool) -> str:
    if change.change == ("added" if before else "removed"):
        return "<missing>"
    return json.dumps(
        change.before if before else change.after, ensure_ascii=False, sort_keys=True
    )


def render_diff(view: Comparison, width: int, mode: str) -> list[str]:
    report = view.report
    wide = width >= 76
    half = (width - 3) // 2
    lines: list[str] = []

    def add(text: str) -> None:
        lines.extend(wrap(text, width))

    def columns(left: str, right: str) -> None:
        if wide:
            for a, b in zip_longest(wrap(left, half), wrap(right, half), fillvalue=""):
                lines.append(pad(a, half) + " │ " + b)
        else:
            add("Baseline   " + left)
            add("Candidate  " + right)

    if mode == "5":
        if view.candidate.cost <= view.baseline.cost:
            return ["No cost increase."]
        add(f"Cost increased {_percent(report.cost_delta_pct)} · cassette totals")
        if wide:
            columns("BASELINE", "CANDIDATE")
        columns(f"${view.baseline.cost:g}", f"${view.candidate.cost:g}")
        return lines

    if mode in ("1", "2"):
        add(
            f"{'PASS' if report.passed else 'FAIL'}   Cost {_percent(report.cost_delta_pct)}   Latency {_percent(report.latency_delta_pct)}"
        )
        for failure in report.failures:
            add("! " + failure)
    changes = defaultdict(list)
    for title, diffs in (
        ("Argument diffs", report.arg_diffs),
        ("Result diffs", report.result_diffs),
        ("Error diffs", report.error_diffs),
    ):
        for change in diffs:
            changes[change.candidate_index].append((title, change))

    count = 0
    for i, j in pairs(view, mode):
        if not count and wide:
            columns("BASELINE", "CANDIDATE")
        count += 1
        call = (
            report.candidate_timeline[j]
            if j is not None
            else report.baseline_timeline[i]
        )
        if call.labels:
            add(("! " if call.failed else "◆ ") + " · ".join(call.labels))
        columns(_call(i, report.baseline_timeline), _call(j, report.candidate_timeline))
        for title, change in changes.get(j, ()):
            add(f"  {title}  {change.path or '<root>'}")
            columns(_value(change, True), _value(change, False))
    if not count:
        add("No matching calls.")
    return lines
