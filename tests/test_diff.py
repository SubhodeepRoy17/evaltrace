from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import JsonValue, ValidationError

from evaltrace.diff import DiffReport, Policy, diff_cassettes, load_policy
from evaltrace.schema import Cassette, CassetteMetadata, ToolCallEvent

_NOW = datetime(2025, 1, 1, tzinfo=UTC)


def call(name: str, **args: JsonValue) -> ToolCallEvent:
    return ToolCallEvent(
        id=name, tool_name=name, args=args, timestamp=_NOW, latency_ms=10
    )


def run(*events: ToolCallEvent, cost: float = 0.0) -> Cassette:
    return Cassette(
        metadata=CassetteMetadata(timestamp=_NOW, total_cost_usd=cost),
        events=list(events),
    )


def test_identical_passes() -> None:
    baseline = run(call("search", city="Pune"))
    original = baseline.model_dump()
    report = diff_cassettes(baseline, baseline.model_copy(deep=True))
    assert report.passed and not report.failures
    assert not report.added_calls and not report.removed_calls
    assert (
        not report.arg_diffs
        and not report.reordered_calls
        and not report.loops_detected
    )
    assert report.cost_delta_pct == report.latency_delta_pct == 0
    assert baseline.model_dump() == original
    assert DiffReport.model_validate(report.model_dump()) == report


def test_new_tool_fails_without_false_reorder() -> None:
    search, book, pay = call("search"), call("book"), call("pay")
    report = diff_cassettes(run(search, book), run(search, pay, book))
    assert not report.passed
    assert report.added_calls == [pay]
    assert report.failures == ["New tool: pay"]
    assert not report.reordered_calls
    assert report.latency_delta_pct == 50


def test_missing_tool_and_yaml_overrides(tmp_path: Path) -> None:
    old, new = run(call("search")), run(call("book"))
    report = diff_cassettes(old, new)
    assert report.removed_calls == old.events
    assert "Missing tool: search" in report.failures
    path = tmp_path / "evaltrace.yaml"
    path.write_text("fail_on_new_tool: false\nfail_on_missing_tool: false\n")
    policy = load_policy(path)
    assert policy.max_loops == 2
    assert diff_cassettes(old, new, policy).passed
    for invalid in ('fail_on_new_tool: "false"', "unknown: 1", "max_loops: -1"):
        path.write_text(invalid)
        with pytest.raises(ValidationError):
            load_policy(path)


def test_nested_argument_changes_and_reordering() -> None:
    old = run(call("search", filters=[{"a/b": 1, "old": None}]), call("book"))
    new = run(call("book"), call("search", filters=[{"a/b": True, "new": None}]))
    report = diff_cassettes(old, new)
    assert report.passed
    assert [m.tool_name for m in report.reordered_calls] == ["book", "search"]
    assert [(d.path, d.change) for d in report.arg_diffs] == [
        ("/filters/0/a~1b", "changed"),
        ("/filters/0/new", "added"),
        ("/filters/0/old", "removed"),
    ]
    drift = report.arg_diffs[0]
    assert drift.before == 1 and drift.after is True
    assert (drift.baseline_index, drift.candidate_index) == (0, 1)


def test_insertion_for_repeated_tool_preserves_exact_matches() -> None:
    a, b, c = [call("lookup", key=k) for k in "abc"]
    report = diff_cassettes(run(a, b), run(c, a, b))
    assert report.added_calls == [c]
    assert not report.arg_diffs and not report.reordered_calls
    assert report.passed


def test_loop_counts_identical_calls_across_intervening_tools() -> None:
    a = call("search", filters={"x": 1, "y": 2})
    b = call("search", filters={"y": 2, "x": 1})
    book = call("book")
    old = run(a, book)
    assert diff_cassettes(old, run(a, book, b)).passed
    new = run(a, book, b, a)
    report = diff_cassettes(old, new)
    assert not report.passed
    (loop,) = report.loops_detected
    assert (loop.tool_name, loop.args, loop.count) == ("search", a.args, 3)
    assert diff_cassettes(old, new, Policy(max_loops=3)).passed


def test_cost_threshold_and_zero_baseline() -> None:
    old = run(cost=0.05)
    boundary = diff_cassettes(old, run(cost=0.06))
    assert boundary.passed and boundary.cost_delta_pct == 20
    report = diff_cassettes(old, run(cost=0.061))
    assert not report.passed and report.cost_delta_pct == 22
    assert "Cost" in report.failures[0]
    assert diff_cassettes(old, run(cost=0.061), Policy(max_cost_increase_pct=22)).passed
    zero = diff_cassettes(run(), old)
    assert not zero.passed and zero.cost_delta_pct is None
    assert diff_cassettes(old, run()).cost_delta_pct == -100


def test_ignored_paths_are_scoped_and_preserve_inputs() -> None:
    old = run(
        call(
            "fetch",
            metadata={"request_id": "a"},
            timestamp=1,
            rows=[{"id": 1, "value": 10}],
            other={"id": "a"},
        )
    )
    new = run(
        call(
            "fetch",
            metadata={"request_id": "b"},
            timestamp=2,
            rows=[{"id": 2, "value": 10}],
            other={"id": "b"},
        )
    )
    original = new.model_dump()
    policy = Policy(
        ignore_fields=["metadata.request_id", "args.timestamp", "args.rows.id"]
    )
    report = diff_cassettes(old, new, policy)
    assert [change.path for change in report.arg_diffs] == ["/other/id"]
    assert new.model_dump() == original
    assert len(diff_cassettes(old, new).arg_diffs) == 4


def test_ignored_values_do_not_reorder_matches_and_loops_still_count() -> None:
    a, b, c = [call("fetch", nonce=n) for n in range(3)]
    policy = Policy(ignore_fields=["args.nonce"])
    report = diff_cassettes(run(a, b), run(b, a, c), policy)
    assert not report.reordered_calls and not report.arg_diffs
    assert not report.passed
    assert report.loops_detected[0].count == 3
    assert all(call.failed for call in report.candidate_timeline)


def test_invalid_policy_paths_and_patterns() -> None:
    with pytest.raises(ValidationError):
        Policy(ignore_fields=["args..timestamp"])
    with pytest.raises(ValidationError):
        Policy(custom_redaction_patterns=["[broken"])


def test_result_changes_follow_matched_calls_and_respect_policy() -> None:
    first, second = call("lookup", key="a"), call("lookup", key="b")
    first.result = {"rows": [{"a/b": 1, "old": None}]}
    second.result = {"ok": True}
    old = run(first, second)
    new = run(
        second,
        first.model_copy(update={"result": {"rows": [{"a/b": True, "new": None}]}}),
    )
    report = diff_cassettes(old, new)
    assert report.passed and not report.arg_diffs
    assert [(d.path, d.change) for d in report.result_diffs] == [
        ("/rows/0/a~1b", "changed"),
        ("/rows/0/new", "added"),
        ("/rows/0/old", "removed"),
    ]
    assert all(
        (d.baseline_index, d.candidate_index) == (0, 1) for d in report.result_diffs
    )
    assert not report.candidate_timeline[1].failed
    strict = Policy(fail_on_result_change=True)
    gated = diff_cassettes(old, new, strict)
    assert not gated.passed and len(gated.failures) == 1
    assert gated.candidate_timeline[1].failed and not gated.candidate_timeline[0].failed
    assert diff_cassettes(old, old, strict).passed
    assert not diff_cassettes(old, run(second, first)).result_diffs


@pytest.mark.parametrize(
    ("before", "after"), [(None, False), (1, True), ("ok", "error"), ([1], None)]
)
def test_root_result_diff_and_legacy_report(
    before: JsonValue, after: JsonValue
) -> None:
    old = call("query")
    old.result = before
    new = old.model_copy(update={"result": after})
    report = diff_cassettes(run(old), run(new))
    (change,) = report.result_diffs
    assert change.path == "" and change.change == "changed"
    assert change.before == before and change.after == after
    legacy = report.model_dump(exclude={"result_diffs"})
    assert DiffReport.model_validate(legacy).result_diffs == []
