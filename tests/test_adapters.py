import json
from pathlib import Path

import pytest

from evaltrace.adapters import (
    export_jsonl,
    export_mermaid,
    export_otel,
    import_jsonl,
    import_otel,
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


def test_otel_nested_usage_precision_and_redaction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['tenant-[0-9]+']")
    span = {
        "spanId": "00000000000000ab",
        "name": "execute_tool fetch",
        "startTimeUnixNano": "1700000000123456789",
        "endTimeUnixNano": "1700000000124691356",
        "attributes": [
            {"key": "gen_ai.tool.name", "value": {"stringValue": "fetch"}},
            {
                "key": "gen_ai.tool.call.arguments",
                "value": {
                    "stringValue": json.dumps(
                        {"nested": [{"password": "private123", "key": "sk-leakedKey"}]}
                    )
                },
            },
            {
                "key": "gen_ai.tool.call.result",
                "value": {
                    "kvlistValue": {
                        "values": [
                            {
                                "key": "items",
                                "value": {
                                    "arrayValue": {
                                        "values": [
                                            {"stringValue": "tenant-123"},
                                            {"intValue": "4"},
                                        ]
                                    }
                                },
                            }
                        ]
                    }
                },
            },
            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "11"}},
            {"key": "gen_ai.usage.output_tokens", "value": {"intValue": "3"}},
            {"key": "gen_ai.usage.cost_usd", "value": {"doubleValue": 0.015}},
        ],
        "status": {"code": 2, "message": "Bearer rawSecret"},
    }
    source = Path("trace.json")
    source.write_text(
        json.dumps(
            {
                "resourceSpans": [
                    {
                        "scopeSpans": [
                            {"spans": [{"name": "GET /api"}]},
                            {"spans": [span]},
                        ]
                    }
                ]
            }
        )
    )
    cassette = import_otel(source)
    (event,) = cassette.events
    assert event.tool_name == "fetch" and event.id == span["spanId"]
    assert event.timestamp.isoformat() == "2023-11-14T22:13:20.123456+00:00"
    assert event.latency_ms == 1.234567
    assert event.result == {"items": ["[REDACTED]", 4]}
    assert event.error == "[REDACTED]"
    assert cassette.metadata.total_tokens == 14
    assert cassette.metadata.total_cost_usd == 0.015
    for raw in ("private123", "sk-leakedKey", "tenant-123", "rawSecret"):
        assert raw not in cassette.model_dump_json()
    exported = export_otel(cassette)
    (saved,) = exported["resourceSpans"][0]["scopeSpans"][0]["spans"]
    for key in ("startTimeUnixNano", "endTimeUnixNano", "name"):
        assert saved[key] == span[key]
    assert saved["status"] == {"code": 2, "message": "[REDACTED]"}
    source.write_text(json.dumps(exported))
    assert import_otel(source) == cassette


@pytest.mark.parametrize("wrapped", [True, False])
def test_otel_flat_spans(tmp_path: Path, wrapped: bool) -> None:
    spans = [
        {"name": "other"},
        {
            "name": "invoke",
            "attributes": {
                "tool.name": "find",
                "tool.args": '{"n":2}',
                "tool.result": "false",
                "total_tokens": 10,
                "cost_usd": 0.1,
            },
            "status": {"code": 1},
        },
        {
            "name": "execute_tool write",
            "attributes": {
                "gen_ai.tool.call.arguments": {"items": [1, 2]},
                "cost_usd": 0.2,
                "tokens": 3,
            },
            "status": {"code": "STATUS_CODE_ERROR"},
            "events": [
                {"name": "exception", "attributes": {"exception.message": "timeout"}}
            ],
        },
    ]
    source = tmp_path / "flat.json"
    source.write_text(json.dumps({"spans": spans} if wrapped else spans))
    cassette = import_otel(source)
    first, second = cassette.events
    assert (
        first.tool_name == "find" and first.args == {"n": 2} and first.result is False
    )
    assert second.tool_name == "write" and second.error == "timeout"
    assert second.args == {"items": [1, 2]}
    assert cassette.metadata.total_tokens == 13
    assert cassette.metadata.total_cost_usd == 0.3


def test_export_otel_redacts_raw_cassette_and_round_trips(
    repeated: str, tmp_path: Path
) -> None:
    cassette = load_json(repeated)
    cassette.metadata.total_tokens = 12
    first = cassette.events[0]
    first.args = {"api_key": "privatevalue"}
    first.result = {"contact": "person@example.org"}
    first.metadata = {"authorization": "privateHeader"}
    first.error = "Bearer rawToken"
    first.args_fingerprint = "a" * 64
    exported = export_otel(cassette)
    assert export_otel(cassette) == exported
    assert first.args["api_key"] == "privatevalue"
    payload = json.dumps(exported)
    for secret in (
        "privatevalue",
        "person@example.org",
        "privateHeader",
        "rawToken",
        "a" * 64,
    ):
        assert secret not in payload
    spans = exported["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len({s["spanId"] for s in spans}) == 3
    for span in spans:
        for field, size in [("spanId", 16), ("traceId", 32)]:
            assert len(span[field]) == size and int(span[field], 16) > 0
    assert [s["status"]["code"] for s in spans] == [2, 1, 1]
    path = tmp_path / "otel.json"
    path.write_text(payload)
    restored = import_otel(path)
    assert restored.metadata == cassette.metadata
    assert restored.events[1:] == cassette.events[1:]
    assert restored.events[0].args == {"api_key": "[REDACTED]"}


def test_otel_multiple_resources_preserve_ids_and_sum_usage(tmp_path: Path) -> None:
    path = tmp_path / "batch.json"
    resources = [{"scopeSpans": [{"spans": [{"name": "root"}]}]}]
    for name, cost in (("fetch", 0.1), ("store", 0.2)):
        span = {
            "spanId": name + "-id",
            "name": "tool." + name,
            "attributes": {"total_tokens": 8, "cost_usd": cost},
        }
        resources.append({"scopeSpans": [{"spans": [span]}]})
    path.write_text(json.dumps({"resourceSpans": resources}))
    cassette = import_otel(path)
    assert [e.id for e in cassette.events] == ["fetch-id", "store-id"]
    assert cassette.metadata.total_tokens == 16
    assert cassette.metadata.total_cost_usd == 0.3
