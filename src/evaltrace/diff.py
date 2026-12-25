"""Compare recorded tool calls without executing tools or reading configuration."""

import json
from collections import Counter, defaultdict, deque
from decimal import Decimal
from math import fsum
from pathlib import Path
from typing import Iterator, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .schema import Cassette, ToolCallEvent


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Policy(_Model):
    fail_on_new_tool: bool = True
    fail_on_missing_tool: bool = True
    max_cost_increase_pct: float = Field(default=20.0, ge=0)
    max_loops: int = Field(default=2, ge=0)


def load_policy(path: str | Path = "evaltrace.yaml") -> Policy:
    """Load a flat YAML policy. An empty file uses all defaults."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return Policy.model_validate({} if data is None else data)


class CallMatch(_Model):
    tool_name: str
    baseline_index: int
    candidate_index: int


class ArgDiff(CallMatch):
    """A change at a JSON Pointer path relative to the call's arguments."""

    path: str
    change: Literal["added", "removed", "changed"]
    before: JsonValue = None
    after: JsonValue = None


class Loop(_Model):
    tool_name: str
    args: dict[str, JsonValue]
    count: int


class TimelineCall(_Model):
    tool_name: str
    latency_ms: float
    labels: list[str]
    failed: bool


class DiffReport(_Model):
    passed: bool
    summary: str
    added_calls: list[ToolCallEvent]
    removed_calls: list[ToolCallEvent]
    reordered_calls: list[CallMatch]
    arg_diffs: list[ArgDiff]
    loops_detected: list[Loop]
    cost_delta_pct: float | None
    latency_delta_pct: float | None
    failures: list[str]
    baseline_timeline: list[TimelineCall] = Field(default_factory=list)
    candidate_timeline: list[TimelineCall] = Field(default_factory=list)


def _canonical(args: dict[str, JsonValue]) -> str:
    return json.dumps(args, sort_keys=True, allow_nan=False)


def _match(old: list[ToolCallEvent], new: list[ToolCallEvent]) -> dict[int, int]:
    """Reserve exact matches first, then pair remaining calls by tool in order."""
    matches: dict[int, int] = {}
    unused = set(range(len(old)))
    for exact in (True, False):

        def key(event: ToolCallEvent) -> tuple[str, str]:
            return event.tool_name, _canonical(event.args) if exact else ""

        available: dict[tuple[str, str], deque[int]] = defaultdict(deque)
        for i, event in enumerate(old):
            if i in unused:
                available[key(event)].append(i)
        for j, event in enumerate(new):
            if j not in matches and (queue := available.get(key(event))):
                matches[j] = queue.popleft()
                unused.remove(matches[j])
    return matches


def _changes(
    match: CallMatch, before: JsonValue, after: JsonValue, path: str = ""
) -> Iterator[ArgDiff]:
    if isinstance(before, dict) and isinstance(after, dict):
        keys = sorted(before.keys() | after.keys())
    elif isinstance(before, list) and isinstance(after, list):
        keys = [str(i) for i in range(max(len(before), len(after)))]
        before = {str(i): item for i, item in enumerate(before)}
        after = {str(i): item for i, item in enumerate(after)}
    else:
        if type(before) is not type(after) or before != after:
            yield ArgDiff(
                **match.model_dump(),
                path=path,
                change="changed",
                before=before,
                after=after,
            )
        return

    for key in keys:
        child = path + "/" + key.replace("~", "~0").replace("/", "~1")
        if key not in before:
            yield ArgDiff(
                **match.model_dump(), path=child, change="added", after=after[key]
            )
        elif key not in after:
            yield ArgDiff(
                **match.model_dump(), path=child, change="removed", before=before[key]
            )
        else:
            yield from _changes(match, before[key], after[key], child)


def _loops(events: list[ToolCallEvent], limit: int) -> list[Loop]:
    counts = Counter((event.tool_name, _canonical(event.args)) for event in events)
    return [
        Loop(tool_name=name, args=json.loads(args), count=count)
        for (name, args), count in counts.items()
        if count > limit
    ]


def _delta(before: float, after: float) -> float | None:
    """A positive value over a zero baseline has no finite percentage."""
    if before == 0:
        return 0.0 if after == 0 else None
    base = Decimal(str(before))
    return float((Decimal(str(after)) - base) * 100 / base)


def diff_cassettes(
    baseline: Cassette, candidate: Cassette, policy: Policy | None = None
) -> DiffReport:
    """Compare calls using zero-based positions. Load YAML separately with load_policy()."""
    policy = policy or Policy()
    old, new = baseline.events, candidate.events
    matches = _match(old, new)
    matched_old = sorted(matches.values())
    used = set(matched_old)
    added = [event for j, event in enumerate(new) if j not in matches]
    removed = [event for i, event in enumerate(old) if i not in used]
    reordered = []
    changes = []
    # Compare ranks among matched calls so an insertion alone is not a reorder.
    for rank, j in enumerate(sorted(matches)):
        i = matches[j]
        match = CallMatch(
            tool_name=new[j].tool_name, baseline_index=i, candidate_index=j
        )
        if i != matched_old[rank]:
            reordered.append(match)
        changes.extend(_changes(match, old[i].args, new[j].args))

    loops = _loops(new, policy.max_loops)
    cost = _delta(baseline.metadata.total_cost_usd, candidate.metadata.total_cost_usd)
    latency = _delta(fsum(e.latency_ms for e in old), fsum(e.latency_ms for e in new))
    failures = []
    old_names = {e.tool_name for e in old}
    new_names = {e.tool_name for e in new}
    if policy.fail_on_new_tool:
        failures.extend(f"New tool: {name}" for name in sorted(new_names - old_names))
    if policy.fail_on_missing_tool:
        failures.extend(
            f"Missing tool: {name}" for name in sorted(old_names - new_names)
        )
    for loop in loops:
        failures.append(
            f"Loop: {loop.tool_name} called {loop.count} times with identical arguments (limit {policy.max_loops})"
        )
    if cost is None:
        failures.append("Cost increased from zero to a positive amount")
    elif cost > policy.max_cost_increase_pct:
        failures.append(
            f"Cost increased by {cost:g}% (limit {policy.max_cost_increase_pct:g}%)"
        )

    loop_keys = {(loop.tool_name, _canonical(loop.args)) for loop in loops}

    def timeline(
        events: list[ToolCallEvent], *, candidate_side: bool
    ) -> list[TimelineCall]:
        changed = {
            d.candidate_index if candidate_side else d.baseline_index for d in changes
        }
        moved = {
            m.candidate_index if candidate_side else m.baseline_index for m in reordered
        }
        matched = matches.keys() if candidate_side else used
        other_names = old_names if candidate_side else new_names
        enforce = (
            policy.fail_on_new_tool if candidate_side else policy.fail_on_missing_tool
        )
        calls = []
        for index, event in enumerate(events):
            labels = []
            failed = False
            if index not in matched:
                labels.append("Added" if candidate_side else "Removed")
                failed = enforce and event.tool_name not in other_names
            if index in moved:
                labels.append("Reordered")
            if index in changed:
                labels.append("Args changed")
            if (
                candidate_side
                and loop_keys
                and (event.tool_name, _canonical(event.args)) in loop_keys
            ):
                labels.append("Loop")
                failed = True
            calls.append(
                TimelineCall(
                    tool_name=event.tool_name,
                    latency_ms=event.latency_ms,
                    labels=labels,
                    failed=failed,
                )
            )
        return calls

    return DiffReport(
        baseline_timeline=timeline(old, candidate_side=False),
        candidate_timeline=timeline(new, candidate_side=True),
        passed=not failures,
        summary=(
            f"{len(added)} added, {len(removed)} removed, {len(reordered)} reordered, "
            f"{len(changes)} argument changes, {len(loops)} loops, {len(failures)} failures"
        ),
        added_calls=added,
        removed_calls=removed,
        reordered_calls=reordered,
        arg_diffs=changes,
        loops_detected=loops,
        cost_delta_pct=cost,
        latency_delta_pct=latency,
        failures=failures,
    )
