from pathlib import Path

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.diff import DiffReport, Policy, diff_cassettes
from evaltrace.formatters import format_html
from evaltrace.schema import load_json

SAMPLES = Path(__file__).resolve().parents[1] / "examples" / "cassettes"


def test_html_preserves_unchanged_calls_and_round_trips() -> None:
    baseline = load_json(SAMPLES / "baseline.json")
    report = diff_cassettes(baseline, baseline)
    html = format_html(DiffReport.model_validate_json(report.model_dump_json()))
    assert html.startswith("<!DOCTYPE html>")
    assert "<style>" in html and "<script" not in html and "<link" not in html
    assert "PASS" in html and "Cost delta" in html and "Latency delta" in html
    assert "Baseline · 1" in html and "Candidate · 1" in html
    assert html.count("<code>find_room</code>") == 2
    assert "No argument changes" in html
    assert "B12" not in html
    baseline.events.clear()
    assert "No tool calls" in format_html(diff_cassettes(baseline, baseline))


def test_html_escapes_failures_and_json_and_marks_loops() -> None:
    old = load_json(SAMPLES / "baseline.json")
    new = load_json(SAMPLES / "candidate.json")
    new.events[0].args = {"city": "</pre><script>alert(1)</script>", "<extra>": None}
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
    assert "&lt;script&gt;" in html and '"Lisbon"' in html


def test_html_timeline_distinguishes_reordering_and_allowed_removal() -> None:
    old = load_json(SAMPLES / "baseline.json")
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
def test_cli_html_output(tmp_path: Path, monkeypatch, status: int) -> None:
    monkeypatch.chdir(tmp_path)
    if status:
        Path("evaltrace.yaml").write_text("max_cost_increase_pct: 5\n")
    args = [
        "diff",
        str(SAMPLES / "baseline.json"),
        str(SAMPLES / "candidate.json"),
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
