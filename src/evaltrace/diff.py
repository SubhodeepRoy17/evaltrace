"""Compare recorded tool calls without executing tools or reading configuration."""

import json
from collections import Counter, defaultdict, deque
from decimal import Decimal
from functools import lru_cache
from typing import Any, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .policy import (
    Policy as Policy,
    filter_args,
    filter_fields,
    load_policy as load_policy,
)
from .privacy import Redactor, Report, _MASK
from .schema import Cassette, ToolCallEvent


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class CallMatch(_Model):
    tool_name: str
    baseline_index: int
    candidate_index: int


class JsonDiff(CallMatch):
    """A change at a JSON Pointer path relative to the call's arguments or result."""

    path: str
    change: Literal["added", "removed", "changed"]
    before: JsonValue = None
    after: JsonValue = None


# Keep the original public import for argument diff consumers.
ArgDiff = JsonDiff


class Loop(_Model):
    tool_name: str
    args: dict[str, JsonValue]
    count: int


class TimelineCall(_Model):
    tool_name: str
    latency_ms: float
    labels: list[str]
    failed: bool


class DiffReport(Report):
    passed: bool
    summary: str
    added_calls: list[ToolCallEvent]
    removed_calls: list[ToolCallEvent]
    reordered_calls: list[CallMatch]
    arg_diffs: list[JsonDiff]
    error_diffs: list[JsonDiff] = Field(default_factory=list)
    result_diffs: list[JsonDiff] = Field(default_factory=list)
    loops_detected: list[Loop]
    cost_delta_pct: float | None
    latency_delta_pct: float | None
    failures: list[str]
    baseline_timeline: list[TimelineCall] = Field(default_factory=list)
    candidate_timeline: list[TimelineCall] = Field(default_factory=list)

    def _display_fields(self, safe: Redactor) -> dict[str, Any]:
        # Bound reuse to this display pass and its policy. Never cache mutable
        # payloads or share raw names and values between reports.
        text = lru_cache(maxsize=256)(safe.text)

        def change(diff: JsonDiff) -> JsonDiff:
            # A JSON Pointer may identify a leaf below a sensitive parent.
            parts = [
                key.replace("~1", "/").replace("~0", "~")
                for key in diff.path.split("/")[1:]
            ]
            field_name = parts[-1] if parts else ""
            hidden = any(safe.sensitive(key) for key in parts)
            path = "".join(
                "/" + text(key).replace("~", "~0").replace("/", "~1") for key in parts
            )

            def display(value: JsonValue) -> JsonValue:
                if hidden and value is not None:
                    return _MASK
                if isinstance(value, str):
                    return text(value, field_name=field_name)
                return safe.clean(value, field_name=field_name)

            return diff.model_copy(
                update={
                    "tool_name": text(diff.tool_name),
                    "path": path,
                    "before": display(diff.before),
                    "after": display(diff.after),
                }
            )

        def public_event(event: ToolCallEvent) -> ToolCallEvent:
            return safe.event(event).model_copy(update={"args_fingerprint": None})

        return {
            "summary": text(self.summary),
            "failures": [safe.failure(item) for item in self.failures],
            "added_calls": [public_event(e) for e in self.added_calls],
            "removed_calls": [public_event(e) for e in self.removed_calls],
            "arg_diffs": [change(d) for d in self.arg_diffs],
            "error_diffs": [change(d) for d in self.error_diffs],
            "result_diffs": [change(d) for d in self.result_diffs],
            "loops_detected": [
                loop.model_copy(
                    update={
                        "tool_name": text(loop.tool_name),
                        "args": safe.clean(loop.args),
                    }
                )
                for loop in self.loops_detected
            ],
            **{
                field: [
                    call.model_copy(
                        update={
                            "tool_name": text(call.tool_name),
                            **(
                                {"labels": [text(label) for label in call.labels]}
                                if isinstance(call, TimelineCall)
                                else {}
                            ),
                        }
                    )
                    for call in getattr(self, field)
                ]
                for field in (
                    "reordered_calls",
                    "baseline_timeline",
                    "candidate_timeline",
                )
            },
        }


def _canonical(args: dict[str, JsonValue]) -> str:
    return json.dumps(args, sort_keys=True, allow_nan=False)


_CallKey = tuple[str, str]


def _keys(events: list[ToolCallEvent]) -> list[_CallKey]:
    return [(event.tool_name, _canonical(event.args)) for event in events]


def _match(old: list[_CallKey], new: list[_CallKey]) -> dict[int, int]:
    """Reserve exact matches first, then pair remaining calls by tool in order."""
    matches: dict[int, int] = {}
    available: dict[_CallKey, deque[int]] = defaultdict(deque)
    for i, key in enumerate(old):
        available[key].append(i)
    for j, key in enumerate(new):
        if queue := available.get(key):
            matches[j] = queue.popleft()

    if len(matches) < min(len(old), len(new)):
        used = set(matches.values())
        remaining: dict[str, deque[int]] = defaultdict(deque)
        for i, (name, _) in enumerate(old):
            if i not in used:
                remaining[name].append(i)
        for j, (name, _) in enumerate(new):
            if j not in matches and (queue := remaining.get(name)):
                matches[j] = queue.popleft()
    return matches


def _changes(
    match: CallMatch, before: JsonValue, after: JsonValue, path: str = ""
) -> Iterator[JsonDiff]:
    if isinstance(before, dict) and isinstance(after, dict):
        keys = sorted(before.keys() | after.keys())
    elif isinstance(before, list) and isinstance(after, list):
        keys = [str(i) for i in range(max(len(before), len(after)))]
        before = {str(i): item for i, item in enumerate(before)}
        after = {str(i): item for i, item in enumerate(after)}
    else:
        if type(before) is not type(after) or before != after:
            yield JsonDiff(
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
            yield JsonDiff(
                **match.model_dump(), path=child, change="added", after=after[key]
            )
        elif key not in after:
            yield JsonDiff(
                **match.model_dump(), path=child, change="removed", before=before[key]
            )
        else:
            yield from _changes(match, before[key], after[key], child)


def normalized_events(cassette: Cassette, policy: Policy) -> list[ToolCallEvent]:
    if not policy.ignore_fields:
        return cassette.events
    return [
        event.model_copy(
            update={
                "args": filter_args(event.args, policy.ignore_fields),
                "result": filter_fields(event.result, policy.ignore_fields, "result"),
            }
        )
        for event in cassette.events
    ]


def detect_loops(events: list[ToolCallEvent], limit: int) -> list[Loop]:
    return _loops(Counter(_keys(events)), limit)


def _loops(counts: Counter[_CallKey], limit: int) -> list[Loop]:
    return [
        Loop(tool_name=name, args=json.loads(args), count=count)
        for (name, args), count in counts.items()
        if count > limit
    ]


def percent_delta(before: float, after: float) -> float | None:
    """A positive value over a zero baseline has no finite percentage."""
    if before == 0:
        return 0.0 if after == 0 else None
    base = Decimal(str(before))
    return float((Decimal(str(after)) - base) * 100 / base)


def diff_cassettes(
    baseline: Cassette, candidate: Cassette, policy: Policy | None = None
) -> DiffReport:
    """Compare calls using zero-based positions. Load YAML separately with load_policy()."""
    return _compare_cassettes(baseline, candidate, policy)[0]


def _compare_cassettes(
    baseline: Cassette, candidate: Cassette, policy: Policy | None
) -> tuple[DiffReport, dict[int, int], set[int]]:
    """Retain alignment and loop positions independently of masked display labels."""
    supplied_policy = policy
    policy = policy or Policy(fail_on_argument_change=False)

    old = normalized_events(baseline, policy)
    new = normalized_events(candidate, policy)
    old_keys, new_keys = _keys(old), _keys(new)
    matches = _match(old_keys, new_keys)
    matched_old = sorted(matches.values())
    used = set(matched_old)
    added = [event for j, event in enumerate(new) if j not in matches]
    removed = [event for i, event in enumerate(old) if i not in used]
    reordered = []
    changes = []
    result_changes = []
    error_changes = []
    # Compare ranks among matched calls so an insertion alone is not a reorder.
    for rank, j in enumerate(sorted(matches)):
        i = matches[j]
        match = CallMatch(
            tool_name=new[j].tool_name, baseline_index=i, candidate_index=j
        )
        if i != matched_old[rank]:
            reordered.append(match)
        if old_keys[i] != new_keys[j]:
            changes.extend(_changes(match, old[i].args, new[j].args))
        if old[i].error != new[j].error:
            error_changes.extend(_changes(match, old[i].error, new[j].error))
        result_changes.extend(_changes(match, old[i].result, new[j].result))

    del old_keys  # Release serialized baseline arguments before building timelines.
    counts = Counter(new_keys)
    loops = _loops(counts, policy.max_loops)
    cost = percent_delta(
        baseline.metadata.total_cost_usd, candidate.metadata.total_cost_usd
    )
    latency = percent_delta(baseline.total_latency_ms, candidate.total_latency_ms)
    failures = []
    old_names = {e.tool_name for e in old}
    new_names = {e.tool_name for e in new}
    if policy.fail_on_new_tool:
        failures.extend(f"New tool: {name}" for name in sorted(new_names - old_names))
    if policy.fail_on_missing_tool:
        failures.extend(
            f"Missing tool: {name}" for name in sorted(old_names - new_names)
        )
    for enabled, field, diffs in (
        (policy.fail_on_argument_change, "arguments", changes),
        (policy.fail_on_error_change, "errors", error_changes),
        (policy.fail_on_result_change, "results", result_changes),
    ):
        if enabled and diffs:
            count = len({d.candidate_index for d in diffs})
            noun = "call" if count == 1 else "calls"
            failures.append(f"Tool {field} changed in {count} matched {noun}")
    if policy.fail_on_reordered_calls and reordered:
        failures.append(f"Reordered calls: {len(reordered)}")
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

    limit = policy.max_latency_increase_pct
    if limit is not None:
        if latency is None:
            failures.append(
                f"Latency increased from zero to a positive duration (limit {limit:g}%)"
            )
        elif latency > limit:
            failures.append(f"Latency increased by {latency:g}% (limit {limit:g}%)")

    loop_indices: set[int] = set()

    def timeline(
        events: list[ToolCallEvent], *, candidate_side: bool
    ) -> list[TimelineCall]:
        changed = {
            d.candidate_index if candidate_side else d.baseline_index for d in changes
        }
        result_changed = {
            d.candidate_index if candidate_side else d.baseline_index
            for d in result_changes
        }
        error_changed = {
            d.candidate_index if candidate_side else d.baseline_index
            for d in error_changes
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
                failed |= policy.fail_on_reordered_calls
            if index in changed:
                labels.append("Args changed")
                failed |= policy.fail_on_argument_change
            if index in error_changed:
                labels.append("Error changed")
                failed |= policy.fail_on_error_change
            if index in result_changed:
                labels.append("Result changed")
                failed |= policy.fail_on_result_change
            if candidate_side and counts[new_keys[index]] > policy.max_loops:
                loop_indices.add(index)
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

    def counted(count: int, noun: str) -> str:
        return f"{count} {noun}" if count == 1 else f"{count} {noun}s"

    report = DiffReport(
        baseline_timeline=timeline(old, candidate_side=False),
        candidate_timeline=timeline(new, candidate_side=True),
        passed=not failures,
        summary=(
            f"{len(added)} added, {len(removed)} removed, {len(reordered)} reordered, "
            f"{counted(len(changes), 'argument change')}, {counted(len(result_changes), 'result change')}, "
            f"{counted(len(error_changes), 'error change')}, "
            f"{counted(len(loops), 'loop')}, {counted(len(failures), 'failure')}"
        ),
        added_calls=added,
        removed_calls=removed,
        reordered_calls=reordered,
        arg_diffs=changes,
        result_diffs=result_changes,
        error_diffs=error_changes,
        loops_detected=loops,
        cost_delta_pct=cost,
        latency_delta_pct=latency,
        failures=failures,
    ).with_policy(supplied_policy)
    # Grade the original values first. Python callers must also receive masked
    # entries, including values extracted from below sensitive parent keys.
    masked = report.model_copy(update=report._display_fields(Redactor(policy.patterns)))
    return masked, matches, loop_indices
