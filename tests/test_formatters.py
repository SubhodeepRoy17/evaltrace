from pathlib import Path

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.diff import DiffReport, Policy, diff_cassettes
from evaltrace.formatters import format_html
from evaltrace.schema import load_json


def test_html_preserves_unchanged_calls_and_round_trips(
    baseline: str,
) -> None:
    original = load_json(baseline)
    report = diff_cassettes(original, original)
    html = format_html(DiffReport.model_validate_json(report.model_dump_json()))
    assert html.startswith("<!DOCTYPE html>")
    assert "<style>" in html and "<script" not in html and "<link" not in html
    assert "PASS" in html and "Cost delta" in html and "Latency delta" in html
    assert "Baseline · 1" in html and "Candidate · 1" in html
    assert html.count("<code>read_index</code>") == 2
    assert "No argument changes" in html
    assert "payload-42" not in html
    original.events.clear()
    assert "No tool calls" in format_html(diff_cassettes(original, original))


def test_html_escapes_failures_and_json_and_marks_loops(
    baseline: str,
    candidate: str,
) -> None:
    old = load_json(baseline)
    new = load_json(candidate)
    new.events[0].args = {
        "partition": "</pre><script>alert(1)</script>",
        "<extra>": None,
    }
    extra = new.events[0].model_copy(update={"tool_name": "<img src=x>"})
    new.events.extend([extra] * 3)
    html = format_html(diff_cassettes(old, new))
    assert "FAIL" in html and '<li class="failure">New tool: &lt;img' in html
    assert html.count('<td class="failure">') == 3
    assert "<dt>Loops</dt><dd>1</dd>" in html
    assert html.count("<details>") == 2
    assert (
        "/&lt;extra&gt;" in html
        and "<em>Missing</em>" in html
        and "<pre>null</pre>" in html
    )
    assert "<script" not in html and "<img" not in html
    assert "&lt;script&gt;" in html and '"alpha"' in html


def test_html_timeline_distinguishes_reordering_and_allowed_removal(
    baseline: str,
) -> None:
    old = load_json(baseline)
    old.events.extend(
        old.events[0].model_copy(update={"tool_name": name}) for name in ("book", "pay")
    )
    new = old.model_copy(update={"events": [old.events[2], old.events[0]]})
    html = format_html(diff_cassettes(old, new, Policy(fail_on_missing_tool=False)))
    assert "PASS" in html and 'class="failure"' not in html
    assert "Removed" in html and "Reordered" in html
    assert html.index("<code>pay") < html.index("<code>book")
    assert "<td>—</td>" in html


@pytest.mark.parametrize("status", [0, 1])
def test_cli_html_output(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch, status: int
) -> None:
    monkeypatch.chdir(tmp_path)
    if status:
        Path("evaltrace.yaml").write_text("max_cost_increase_pct: 5\n")
    args = [
        "diff",
        baseline,
        candidate,
        "--format",
        "html",
    ]
    result = CliRunner().invoke(app, [*args, "--output", "report.html"])
    assert result.exit_code == status, result.output
    html = Path("report.html").read_text(encoding="utf-8")
    assert ("FAIL" if status else "PASS") in html
    assert "+10.00%" in html and "-10.00%" in html
    assert "<!DOCTYPE" not in result.output
    assert CliRunner().invoke(app, args).output.strip() == html
    assert CliRunner().invoke(app, [*args, "--output", "."]).exit_code == 2


def test_imported_secrets_are_masked_after_comparison(imported_traces) -> None:
    from evaltrace.formatters import (
        format_terminal,
        format_github_markdown,
        format_json,
    )

    left, right, secrets = imported_traces
    report = diff_cassettes(load_json(left), load_json(right))
    raw = report.model_dump()
    assert not report.passed and len(report.loops_detected) == 1
    (change,) = report.arg_diffs
    assert change.before == change.after == "[REDACTED]"
    assert change.change == "changed"
    for render in (format_terminal, format_github_markdown, format_html, format_json):
        text = render(report)
        assert "[REDACTED]" in text and "/users/0/password/value" in text
        assert all(secret not in text for secret in secrets)
    public = DiffReport.model_validate_json(report.model_dump_json())
    assert public.arg_diffs[0].before == public.arg_diffs[0].after == "[REDACTED]"
    assert report.model_dump() == raw


def test_custom_pointer_keys_and_tool_names_are_redacted(baseline: str) -> None:
    old = load_json(baseline)
    new = old.model_copy(deep=True)
    new.events[0].args["internal/name"] = "ok"
    new.events.append(new.events[0].model_copy(update={"tool_name": "internal/name"}))
    report = diff_cassettes(
        old, new, Policy(custom_redaction_patterns=["^internal/name$"])
    )
    for output in (format_html(report), report.model_dump_json()):
        assert "internal" not in output


def test_nested_encoded_error_stays_valid_json(baseline: str) -> None:
    import json
    from evaltrace.schema import Cassette

    trace = load_json(baseline)
    trace.events[0].error = json.dumps(
        {"data": [{"password": ["hidden", "alsoHidden"]}], "code": 123}
    )
    report = diff_cassettes(Cassette(), trace)
    encoded = report.model_dump_json()
    assert "hidden" not in encoded and "alsoHidden" not in encoded
    error = json.loads(encoded)["added_calls"][0]["error"]
    assert json.loads(error) == {"data": [{"password": "[REDACTED]"}], "code": 123}
    restored = DiffReport.model_validate_json(encoded)
    assert json.loads(restored.model_dump_json())["added_calls"][0]["error"] == error


@pytest.mark.parametrize("fmt", ["terminal", "markdown", "html", "json"])
def test_cli_reports_all_policy_failures_and_masks_values(
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    import json
    from evaltrace.schema import save_json

    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    policy = Path("evaltrace.yaml")
    assert "fail_on_argument_change: true" in policy.read_text()
    assert "fail_on_reordered_calls: false" in policy.read_text()
    assert "fail_on_result_change: false" in policy.read_text()
    assert "max_latency_increase_pct: null" in policy.read_text()
    policy.write_text(
        "fail_on_argument_change: true\nfail_on_result_change: true\n"
        "fail_on_reordered_calls: true\nmax_latency_increase_pct: 10\n"
    )
    old = load_json(baseline)
    old.events.append(old.events[0].model_copy(update={"tool_name": "second"}))
    new = old.model_copy(deep=True)
    new.events.reverse()
    new.events[1].args["password"] = "sensitive-value"
    new.events[1].result = {"data": ["Bearer hidden-value"]}
    new.events[1].latency_ms = 150
    save_json(old, "old.json")
    save_json(new, "new.json")
    result = runner.invoke(app, ["diff", "old.json", "new.json", "--format", fmt])
    assert result.exit_code == 1, result.output
    text = result.output
    assert "Latency increased by 25% (limit 10%)" in text
    assert "sensitive-value" not in text and "hidden-value" not in text
    assert "[REDACTED]" in text and "/data/0" in text
    if fmt == "json":
        data = json.loads(text)
        assert len(data["failures"]) == 4 and data["latency_delta_pct"] == 25
        assert len(data["reordered_calls"]) == 2 and data["result_diffs"]
    else:
        assert "Reordered calls" in text and "Result diffs" in text
        assert ("#1 → #2" if fmt == "html" else "#1 -> #2") in text


def test_all_reports_mask_embedded_json_and_added_event_metadata(baseline: str) -> None:
    import json
    from evaltrace.formatters import (
        format_terminal,
        format_github_markdown,
        format_json,
    )

    old = load_json(baseline)
    new = old.model_copy(deep=True)
    for event, suffix in [(old.events[0], "old"), (new.events[0], "new")]:
        message = "Traceback:\nError: " + json.dumps(
            {"nested": [{"password": ["opaqueCanary" + suffix, "tailCanary"]}]}
        )
        event.args = {"logs": [[message]]}
        event.result = {"items": [{"detail": message, "call": "555-0199"}]}
    new.events.append(
        new.events[0].model_copy(
            update={
                "tool_name": "added",
                "metadata": {
                    "layers": [
                        {"clientSecret": "metaCanary", "contact": "+91-98765-43210"}
                    ]
                },
                "args_fingerprint": "a" * 64,
                "error": "Authorization: Basic YWJjZA==",
            }
        )
    )
    report = diff_cassettes(old, new)
    assert report.arg_diffs and report.result_diffs
    assert "opaqueCanary" in old.events[0].args["logs"][0][0]
    for render in (format_terminal, format_github_markdown, format_html, format_json):
        output = render(report)
        assert "[REDACTED]" in output
        for secret in ("Canary", "555-0199", "98765-43210", "a" * 64, "YWJjZA"):
            assert secret not in output
