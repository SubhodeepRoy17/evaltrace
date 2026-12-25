import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.diff import Policy, load_policy
from evaltrace.schema import load_json, save_json

runner = CliRunner()
samples = Path(__file__).resolve().parents[1] / "examples" / "cassettes"
baseline = str(samples / "baseline.json")
candidate = str(samples / "candidate.json")


def test_init_preserves_existing_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    assert load_policy() == Policy()
    path = tmp_path / "evaltrace.yaml"
    path.write_text("max_loops: 4\n")
    assert runner.invoke(app, ["init"]).exit_code != 0
    assert load_policy().max_loops == 4


def test_diff_status_and_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    args = ["diff", baseline, candidate]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "PASS" in result.output and "Latency -10.00%" in result.output
    Path("evaltrace.yaml").write_text("max_cost_increase_pct: 5\n")
    failed = runner.invoke(app, args)
    assert failed.exit_code == 1
    assert "FAIL" in failed.output and "Cost increased" in failed.output
    Path("other.yaml").write_text("max_cost_increase_pct: 10\n")
    assert runner.invoke(app, [*args, "--policy", "other.yaml"]).exit_code == 0
    assert runner.invoke(app, [*args, "--policy", "missing.yaml"]).exit_code == 2


def test_markdown_failure_includes_details(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run = load_json(candidate)
    run.events *= 3
    save_json(run, "loop.json")
    result = runner.invoke(app, ["diff", baseline, "loop.json", "--format", "markdown"])
    assert result.exit_code == 1, result.output
    assert "## Evaltrace — FAIL" in result.output
    assert "| Added | Removed |" in result.output
    assert "<details><summary>Argument diffs (1)" in result.output
    assert "<details><summary>Loops (1)" in result.output
    assert '"Lisbon" -> "Porto"' in result.output
    assert result.output.count("<details>") == result.output.count("</details>")


def test_proxy_forwards_server_flags(monkeypatch) -> None:
    def fake_proxy(command, *, record_path, replay_path):
        assert command == ["server", "--record", "--help"]
        assert record_path is None and replay_path == Path("calls.json")
        return 7

    monkeypatch.setattr("evaltrace.cli.run_proxy", fake_proxy)
    args = ["proxy", "--replay", "calls.json", "--", "server", "--record", "--help"]
    assert runner.invoke(app, args).exit_code == 7
    assert runner.invoke(app, ["proxy", "--record", "out", *args[1:]]).exit_code == 2


def test_doctor_stats_and_redaction(tmp_path: Path) -> None:
    cassette = load_json(baseline)
    cassette.events[0].args = {"api_key": "[REDACTED]", "log": "token=[REDACTED]"}
    cassette.events *= 2
    path = tmp_path / "safe.json"
    save_json(cassette, path)
    result = runner.invoke(app, ["doctor", str(path)])
    assert result.exit_code == 0, result.output
    assert "Events: 2" in result.output
    assert "Unique tools: 1" in result.output
    assert "Total cost: $0.01" in result.output
    assert "Total latency: 200.00 ms" in result.output
    assert "No potential secrets or PII detected" in result.output


@pytest.mark.parametrize(
    "data",
    [
        '{"events":',
        '{"metadata":{"total_tokens":"sk-sensitive"}}',
        '{"sk-sensitive":1}',
    ],
)
def test_doctor_invalid_schema_hides_input(tmp_path: Path, data: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(data)
    result = runner.invoke(app, ["doctor", str(path)])
    assert result.exit_code == 1
    assert "Schema error" in result.output
    assert "sk-sensitive" not in result.output


@pytest.mark.parametrize(
    "secret",
    [
        {"api_key": "private-value"},
        {"access_token": "private-value"},
        "Bearer private-value",
        "sk-private-value",
        "password=private-value",
        {"sk-private-value": True},
        "ghp_privatevalue",
    ],
)
def test_doctor_nested_secrets(tmp_path: Path, secret: object) -> None:
    cassette = load_json(baseline)
    cassette.events[0].result = {"records": [{"credentials": secret}]}
    path = tmp_path / "leak.json"
    save_json(cassette, path)
    original = path.read_bytes()
    result = runner.invoke(app, ["doctor", str(path)])
    assert result.exit_code == 1
    assert "unredacted secret at $.events[0].result" in result.output
    assert "private" not in result.output
    assert path.read_bytes() == original


def test_doctor_reports_multiple_locations_without_values(tmp_path: Path) -> None:
    cassette = load_json(baseline)
    cassette.metadata.model = "sk-hidden"
    cassette.events[0].args = {"nested": [{"password": "hidden"}]}
    cassette.events[0].error = "Failed with Bearer hidden"
    path = tmp_path / "multiple.json"
    save_json(cassette, path)
    result = runner.invoke(app, ["doctor", str(path)])
    assert result.exit_code == 1
    for location in ("$.metadata.model", "$.events[0].args", "$.events[0].error"):
        assert location in result.output
    assert "hidden" not in result.output


def test_doctor_pii_is_a_warning(tmp_path: Path) -> None:
    cassette = load_json(baseline)
    values = ["person@example.org", "123-45-6789", "+1 (415) 555-0100"]
    cassette.events[0].args = {"contact": values}
    path = tmp_path / "pii.json"
    save_json(cassette, path)
    result = runner.invoke(app, ["doctor", str(path)])
    assert result.exit_code == 0
    for kind in ("email", "SSN", "phone"):
        assert f"potential PII ({kind})" in result.output
    assert all(value not in result.output for value in values)


def test_doctor_custom_patterns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path("evaltrace.yaml")
    path.write_text(r"custom_redaction_patterns: ['employee-\d+']")
    cassette = load_json(baseline)
    cassette.events[0].result = [{"message": "hello employee-1234"}]
    save_json(cassette, "leak.json")
    result = runner.invoke(app, ["doctor", "leak.json"])
    assert result.exit_code == 1
    assert (
        "$.events[0].result" in result.output and "employee-1234" not in result.output
    )
    assert runner.invoke(app, ["doctor", baseline]).exit_code == 0
    path.write_text("custom_redaction_patterns: ['[invalid']")
    result = runner.invoke(app, ["doctor", baseline])
    assert result.exit_code == 1 and "evaltrace.yaml" in result.output


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.chdir(tmp_path)
    for folder in ("old", "new"):
        Path(folder).mkdir()
        Path(folder, "notes.txt").write_text("ignore me")
        save_json(load_json(baseline), Path(folder, "small.json"))
        large = load_json(baseline)
        large.metadata.total_cost_usd = 0.09
        save_json(large, Path(folder, "large.json"))
    save_json(load_json(candidate), "new/small.json")
    return ["run", "old", "new"]


def test_run_pass_and_weighted_cost(suite: list[str]) -> None:
    terminal = runner.invoke(app, suite)
    assert terminal.exit_code == 0, terminal.output
    assert all(
        label in terminal.output
        for label in ("PASS", "Total", "Passed", "Failed", "Missing", "+1.00%")
    )
    result = runner.invoke(app, [*suite, "--format", "json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["passed"] is True
    assert data["summary"] == dict(
        total=2,
        passed=2,
        failed=0,
        missing=0,
        baseline_cost_usd=pytest.approx(0.1),
        candidate_cost_usd=pytest.approx(0.101),
        cost_delta_pct=pytest.approx(1),
    )
    assert [row["filename"] for row in data["results"]] == ["large.json", "small.json"]
    assert data["results"][1]["report"]["arg_diffs"][0]["path"] == "/city"


def test_run_failing_policy_still_writes_json(suite: list[str]) -> None:
    Path("tight.yaml").write_text("max_cost_increase_pct: 5\n")
    result = runner.invoke(
        app,
        [
            *suite,
            "--policy",
            "tight.yaml",
            "--format",
            "json",
            "--output",
            "suite.json",
        ],
    )
    assert result.exit_code == 1 and not result.output
    data = json.loads(Path("suite.json").read_text())
    assert not data["passed"]
    assert data["summary"]["failed"] == data["summary"]["passed"] == 1
    assert "Cost" in data["results"][1]["report"]["failures"][0]


def test_run_missing_both_directions_and_policy_failure(suite: list[str]) -> None:
    save_json(load_json(baseline), "old/removed.json")
    save_json(load_json(candidate), "new/extra.json")
    Path("evaltrace.yaml").write_text("max_cost_increase_pct: 0\n")
    result = runner.invoke(app, [*suite, "--format", "json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    summary = data["summary"]
    assert [summary[k] for k in ("total", "passed", "failed", "missing")] == [
        4,
        1,
        1,
        2,
    ]
    assert summary["cost_delta_pct"] == pytest.approx(1)
    assert {
        row["filename"]: row["missing_side"]
        for row in data["results"]
        if row["status"] == "missing"
    } == {"removed.json": "candidate", "extra.json": "baseline"}


@pytest.mark.parametrize("fmt", ["terminal", "markdown", "html"])
def test_run_missing_only_and_formats(suite: list[str], fmt: str) -> None:
    Path("new/small.json").rename("new/<other>.json")
    result = runner.invoke(app, [*suite, "--format", fmt])
    assert result.exit_code == 1
    assert "Missing candidate" in result.output and "Missing baseline" in result.output
    if fmt == "html":
        assert result.output.startswith("<!DOCTYPE html>")
        assert "&lt;other&gt;" in result.output and "<other>" not in result.output
    if fmt == "markdown":
        assert "| Total | Passed | Failed | Missing |" in result.output


def test_run_empty_or_invalid_input(tmp_path: Path) -> None:
    args = ["run", str(tmp_path), str(tmp_path), "--format", "json"]
    assert runner.invoke(app, args).exit_code == 2
    (tmp_path / "broken.json").write_text("{")
    result = runner.invoke(app, args)
    assert result.exit_code == 2 and "broken.json" in result.output


def test_diff_json_pass_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    args = ["diff", baseline, candidate, "--format", "json"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert json.loads(result.output)["passed"] is True
    Path("evaltrace.yaml").write_text("max_cost_increase_pct: 1\n")
    result = runner.invoke(app, [*args, "--output", "diff.json"])
    assert result.exit_code == 1 and not result.output
    report = json.loads(Path("diff.json").read_text())
    assert report["passed"] is False and report["failures"]


def test_stats_single_directory_and_loop_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cassette = load_json(baseline)
    cassette.metadata.total_tokens = 100
    save_json(cassette, "cases/first.json")
    single = runner.invoke(app, ["stats", "cases/first.json"])
    assert single.exit_code == 0 and "1x find_room" in single.output
    assert "Average latency: 100.00 ms" in single.output
    cassette.events *= 2
    cassette.events.append(
        cassette.events[0].model_copy(update={"tool_name": "book", "latency_ms": 20.0})
    )
    save_json(cassette, "cases/second.json")
    result = runner.invoke(app, ["stats", "cases"])
    assert result.exit_code == 0
    assert "Average latency: 80.00 ms" in result.output
    assert (
        "Total tokens: 200" in result.output
        and "Total cost: $0.020000" in result.output
    )
    assert result.output.index("3x find_room") < result.output.index("1x book")
    assert "Loop hotspots\n  None" in result.output
    Path("evaltrace.yaml").write_text("max_loops: 1\n")
    assert (
        "2x find_room  (second.json)" in runner.invoke(app, ["stats", "cases"]).output
    )


def test_stats_no_events(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text("{}")
    result = runner.invoke(app, ["stats", str(path)])
    assert result.exit_code == 0 and "Average latency: 0.00 ms" in result.output
