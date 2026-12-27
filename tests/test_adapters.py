import json
from pathlib import Path

import pytest

from evaltrace.adapters import (
    export_jsonl,
    export_mermaid,
    import_jsonl,
    merge_cassettes,
)
from evaltrace.diff import diff_cassettes
from evaltrace.policy import Policy
from evaltrace.schema import Cassette, CassetteMetadata, load_json, save_json
from evaltrace.suite import collect_stats, compare_suite


def test_import_tool_log(tmp_path: Path) -> None:
    path = tmp_path / "calls.jsonl"
    path.write_text(
        '{"tool_name":"search","args":{"q":"café"},"result":[false,0],"latency":3.5}\n'
        '\n{"tool_name":"fetch","error":"timeout","latency_ms":42}\n',
        encoding="utf-8",
    )
    cassette = import_jsonl(path)
    assert cassette == import_jsonl(path)
    first, second = cassette.events
    assert first.id == "1" and first.tool_name == "search"
    assert first.args == {"q": "café"} and first.result == [False, 0]
    assert first.latency_ms == 3.5
    assert second.id == "2" and second.error == "timeout" and second.args == {}
    assert cassette.total_latency_ms == 45.5


@pytest.mark.parametrize("empty", [True, False])
def test_jsonl_round_trip(repeated: str, tmp_path: Path, empty: bool) -> None:
    cassette = load_json(repeated)
    cassette.metadata.total_tokens = 112
    cassette.events[-1].error = "line one\nline two"
    if empty:
        cassette.events.clear()
    path = tmp_path / "logs" / "output.jsonl"
    export_jsonl(cassette, path)
    assert import_jsonl(path) == cassette
    if not empty:
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert [row["tool_name"] for row in rows] == [
            e.tool_name for e in cassette.events
        ]


@pytest.mark.parametrize("bad", ["{", "[]", "{}", '{"tool_name":"x","latency":-1}'])
def test_invalid_line_number(tmp_path: Path, bad: str) -> None:
    path = tmp_path / "input.jsonl"
    path.write_text('{"tool_name":"ok"}\n\n' + bad)
    with pytest.raises(ValueError, match="line 3"):
        import_jsonl(path)


def test_mermaid_reuses_participants_and_escapes_labels(
    repeated: str,
) -> None:
    cassette = load_json(repeated)
    cassette.events[-1].error = "sensitive error"
    cassette.events[-1].tool_name = "x;\nAgent->>B: injected"
    diagram = export_mermaid(cassette)
    assert diagram.startswith("sequenceDiagram\n    participant Agent\n")
    assert diagram.count("participant Tool1 as read_index") == 1
    assert diagram.count("Agent->>Tool") == len(cassette.events)
    assert "Tool1-->>Agent: ok" in diagram
    assert f"Tool2-->>Agent: error ({cassette.events[-1].latency_ms:.2f} ms)" in diagram
    assert "sensitive error" not in diagram and "Agent->>B" not in diagram


def test_merge_preserves_order_and_inputs(
    baseline: str,
    candidate: str,
) -> None:
    left = load_json(baseline)
    right = load_json(candidate)
    left.metadata.total_tokens = 19
    right.metadata.total_tokens = 31
    right.metadata.model = "other"
    right.metadata.prompt_hash = "other"
    merged = merge_cassettes([right, left])
    assert [e.args["partition"] for e in merged.events] == ["beta", "alpha"]
    assert [e.id for e in merged.events] == ["1", "2"]
    assert left.events[0].id == "1"
    assert merged.metadata.total_tokens == 50
    assert merged.metadata.total_cost_usd == pytest.approx(0.021)
    assert merged.total_latency_ms == 190
    assert merged.metadata.model == "mixed" and merged.metadata.prompt_hash == ""


def test_merged_cost_at_policy_limit(tmp_path: Path) -> None:
    def run(cost: float) -> Cassette:
        return Cassette(metadata=CassetteMetadata(total_cost_usd=cost))

    baseline = run(0.25)
    merged = merge_cassettes([run(0.10), run(0.20)])
    report = diff_cassettes(baseline, merged)
    assert report.passed and report.cost_delta_pct == 20
    above = merge_cassettes([run(0.10), run(0.200001)])
    assert not diff_cassettes(baseline, above).passed

    before, after = tmp_path / "before", tmp_path / "after"
    for name, cost in [("a.json", 0.10), ("b.json", 0.20)]:
        save_json(run(0.125), before / name)
        save_json(run(cost), after / name)
    summary = compare_suite(before, after, Policy()).summary
    assert summary.cost_delta_pct == 20
    assert summary.candidate_cost_usd == merged.metadata.total_cost_usd == 0.30
    assert collect_stats(after, Policy()).total_cost_usd == 0.30
