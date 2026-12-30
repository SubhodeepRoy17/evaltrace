import json
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from typer.testing import CliRunner

from evaltrace import __version__
from evaltrace.cli import app
from evaltrace.diff import Policy, load_policy
from evaltrace.schema import load_json, save_json

runner = CliRunner()


def test_init_preserves_existing_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    assert load_policy() == Policy()
    path = tmp_path / "evaltrace.yaml"
    path.write_text("max_loops: 4\n")
    assert runner.invoke(app, ["init"]).exit_code != 0
    assert load_policy().max_loops == 4


def test_diff_status_and_policy(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch
) -> None:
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


def test_markdown_failure_includes_details(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch
) -> None:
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
    assert '"alpha" -> "beta"' in result.output
    assert result.output.count("<details>") == result.output.count("</details>")


def test_proxy_forwards_server_flags(monkeypatch) -> None:
    def fake_proxy(command, *, url, record_path, replay_path):
        assert url is None
        assert command == ["server", "--record", "--help"]
        assert record_path is None and replay_path == Path("calls.json")
        return 7

    monkeypatch.setattr("evaltrace.cli.run_proxy", fake_proxy)
    args = ["proxy", "--replay", "calls.json", "--", "server", "--record", "--help"]
    assert runner.invoke(app, args).exit_code == 7
    assert runner.invoke(app, ["proxy", "--record", "out", *args[1:]]).exit_code == 2


def test_doctor_stats_and_redaction(baseline: str, tmp_path: Path) -> None:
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
def test_doctor_nested_secrets(baseline: str, tmp_path: Path, secret: object) -> None:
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


def test_doctor_reports_multiple_locations_without_values(
    baseline: str, tmp_path: Path
) -> None:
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


def test_doctor_pii_is_a_warning(baseline: str, tmp_path: Path) -> None:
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
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
def suite(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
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
    assert data["results"][1]["report"]["arg_diffs"][0]["path"] == "/partition"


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


def test_run_missing_both_directions_and_policy_failure(
    baseline: str, candidate: str, suite: list[str]
) -> None:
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
    Path("new/small.json").rename("new/other&more.json")
    result = runner.invoke(app, [*suite, "--format", fmt])
    assert result.exit_code == 1
    assert "Missing candidate" in result.output and "Missing baseline" in result.output
    if fmt == "html":
        assert result.output.startswith("<!DOCTYPE html>")
        assert "other&amp;more.json" in result.output
        assert "other&more.json" not in result.output
    if fmt == "markdown":
        assert "| Total | Passed | Failed | Missing |" in result.output


def test_run_empty_or_invalid_input(tmp_path: Path) -> None:
    args = ["run", str(tmp_path), str(tmp_path), "--format", "json"]
    assert runner.invoke(app, args).exit_code == 2
    (tmp_path / "broken.json").write_text("{")
    result = runner.invoke(app, args)
    assert result.exit_code == 2 and "broken.json" in result.output


def test_diff_json_pass_and_failure(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cassette = load_json(baseline)
    cassette.metadata.total_tokens = 100
    save_json(cassette, "cases/first.json")
    single = runner.invoke(app, ["stats", "cases/first.json"])
    assert single.exit_code == 0 and "1x read_index" in single.output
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
    assert result.output.index("3x read_index") < result.output.index("1x book")
    assert "Loop hotspots\n  None" in result.output
    Path("evaltrace.yaml").write_text("max_loops: 1\n")
    assert (
        "2x read_index  (second.json)" in runner.invoke(app, ["stats", "cases"]).output
    )


def test_stats_no_events(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text("{}")
    result = runner.invoke(app, ["stats", str(path)])
    assert result.exit_code == 0 and "Average latency: 0.00 ms" in result.output


def test_inspect_timeline(
    repeated: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cassette = load_json(repeated)
    first, second, third = cassette.events
    first.latency_ms = 0
    second.latency_ms = 50
    second.result = {
        "usage": {"total_tokens": 8, "cost_usd": 0.004},
        "text": "a" * 100 + "end-marker",
    }
    third.error = "failed for jane@example.org"
    cassette.metadata.total_tokens = 12
    save_json(cassette, "session.json")
    result = runner.invoke(app, ["inspect", "session.json"])
    assert result.exit_code == 0, result.output
    assert result.output.count("LOOP ×3") == 3
    assert "#01  read_index" in result.output and "#03" in result.output
    assert "░" * 20 in result.output and "█" * 20 in result.output
    assert "█" * 10 + "░" * 10 in result.output
    assert "12 tokens" in result.output and "8 tokens · $0.004000" in result.output
    assert "ERROR" in result.output and "[REDACTED]" in result.output
    assert "end-marker" not in result.output and "\x1b" not in result.output
    full = runner.invoke(app, ["inspect", "session.json", "--full"])
    assert "end-marker" in full.output and "jane@example.org" not in full.output


def test_inspect_terminal_color(baseline: str, monkeypatch: pytest.MonkeyPatch) -> None:
    terminal = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr("evaltrace.cli.sys", SimpleNamespace(stdout=terminal))
    monkeypatch.delenv("NO_COLOR", raising=False)
    args = ["inspect", baseline]
    colored = runner.invoke(app, args, color=True)
    assert colored.exit_code == 0 and "\x1b[" in colored.output
    monkeypatch.setenv("NO_COLOR", "")
    plain = runner.invoke(app, args, color=True)
    assert plain.exit_code == 0 and "\x1b[" not in plain.output


def test_inspect_zero_and_empty(baseline: str, tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text("{}")
    assert "0 calls" in runner.invoke(app, ["inspect", str(path)]).output
    cassette = load_json(baseline)
    cassette.events[0].latency_ms = 0
    save_json(cassette, path)
    assert "░" * 20 in runner.invoke(app, ["inspect", str(path)]).output


def test_redact_output_and_stdout(
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path("raw.json")
    Path("custom.yaml").write_text(r"custom_redaction_patterns: ['staff-\d+']")
    cassette = load_json(baseline)
    event = cassette.events[0]
    cassette.metadata.model = "staff-234"
    event.args = {
        "token": "hidden",
        "nested": [{"contact": "jane@example.org", "note": "staff-234"}],
    }
    event.result = {
        "text": "123-45-6789 and (415) 555-0100",
        "code": "ghp_123abc",
        "safe": True,
    }
    event.error = "denied Bearer private"
    save_json(cassette, path)
    original = path.read_bytes()
    args = ["redact", str(path), "--policy", "custom.yaml"]
    stdout = runner.invoke(app, args)
    assert stdout.exit_code == 0
    for item in (
        "staff-234",
        "hidden",
        "jane@example.org",
        "123-45-6789",
        "555-0100",
        "ghp_123abc",
        "private",
    ):
        assert item not in stdout.output
    assert json.loads(stdout.output)["events"][0]["result"]["safe"] is True
    result = runner.invoke(app, [*args, "--output", "clean/copy.json"])
    assert result.exit_code == 0 and not result.output
    assert path.read_bytes() == original
    assert load_json("clean/copy.json").model_dump(mode="json") == json.loads(
        stdout.output
    )
    assert runner.invoke(app, ["doctor", "clean/copy.json"]).exit_code == 0


def test_redact_in_place_and_conflicts(
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['acct-[0-9]+']")
    cassette = load_json(baseline)
    cassette.events[0].result = "acct-123 sk-example"
    path = Path("raw.json")
    save_json(cassette, path)
    original = path.read_bytes()
    args = ["redact", str(path)]
    for flags in (
        ["--in-place", "--output", "copy.json"],
        ["--output", str(path)],
        ["--in-place", "--policy", "missing"],
    ):
        assert runner.invoke(app, [*args, *flags]).exit_code == 2
        assert path.read_bytes() == original
    result = runner.invoke(app, [*args, "--in-place"])
    assert result.exit_code == 0
    assert load_json(path).events[0].result == "[REDACTED] [REDACTED]"
    path.write_text('{"token":"do-not-print"}')
    result = runner.invoke(app, [*args, "--in-place"])
    assert result.exit_code == 2 and "do-not-print" not in result.output
    assert path.read_text() == '{"token":"do-not-print"}'


@pytest.mark.parametrize("args", [["inspect"], ["redact"], ["diff", "--watch"]])
def test_missing_cassette(baseline: str, args: list[str], tmp_path: Path) -> None:
    if "--watch" in args:
        args = [*args, baseline]
    result = runner.invoke(app, [*args, str(tmp_path / "missing.json")])
    assert result.exit_code == 2
    assert "Cannot" in result.output and "Traceback" not in result.output


def test_diff_watch_recovers_and_stops(
    baseline: str,
    candidate: str,
    repeated: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    save_json(load_json(baseline), "left.json")
    save_json(load_json(candidate), "right.json")
    Path("rule.yaml").write_text("max_cost_increase_pct: 5")
    changes = iter(
        [
            lambda: None,
            lambda: Path("right.json").write_text("{"),
            lambda: save_json(load_json(baseline), "right.json"),
            lambda: save_json(load_json(repeated), "left.json"),
        ]
    )

    def tick(seconds: float) -> None:
        change = next(changes, None)
        if change is None:
            raise KeyboardInterrupt
        change()

    monkeypatch.setattr("evaltrace.cli.time.sleep", tick)
    result = runner.invoke(
        app, ["diff", "--watch", "left.json", "right.json", "--policy", "rule.yaml"]
    )
    assert result.exit_code == 0, result.output
    assert result.output.count("Evaltrace |") == 3
    assert (
        "FAIL" in result.output
        and "PASS" in result.output
        and "2 removed" in result.output
    )
    assert "Waiting for valid" in result.output and "\x1b" not in result.output


def test_cli_jsonl_roundtrip_and_mermaid(baseline: str, tmp_path: Path) -> None:
    log = tmp_path / "calls.jsonl"
    trace = tmp_path / "cassette.json"
    for fmt, path in [("jsonl", log), ("mermaid", tmp_path / "trace.mmd")]:
        args = ["export", baseline, "--format", fmt]
        stdout = runner.invoke(app, args)
        assert stdout.exit_code == 0, stdout.output
        saved = runner.invoke(app, [*args, "--output", str(path)])
        assert saved.exit_code == 0 and not saved.output
        assert path.read_text() == stdout.output
    assert stdout.output.startswith("sequenceDiagram\n")
    assert json.loads(log.read_text())["tool_name"] == "read_index"
    result = runner.invoke(app, ["import", str(log), "--output", str(trace)])
    assert result.exit_code == 0, result.output
    assert load_json(trace) == load_json(baseline)


def test_cli_merge(baseline: str, candidate: str, tmp_path: Path) -> None:
    output = tmp_path / "nested" / "merged.json"
    result = runner.invoke(
        app, ["merge", baseline, candidate, baseline, "--output", str(output)]
    )
    assert result.exit_code == 0, result.output
    assert "290.00 ms" in result.output
    merged = load_json(output)
    assert [e.args["partition"] for e in merged.events] == ["alpha", "beta", "alpha"]
    assert merged.metadata.total_cost_usd == pytest.approx(0.031)
    assert merged.total_latency_ms == 290


def test_cli_conversion_errors_preserve_destination(
    baseline: str, tmp_path: Path
) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"tool_name":"ok"}\n{"token":"never-print"}')
    output = tmp_path / "existing"
    output.write_text("keep")
    for args in (
        ["import", str(bad)],
        ["export", str(bad), "--format", "jsonl"],
        ["export", baseline, "--format", "unknown"],
        ["merge", baseline],
        ["merge", baseline, str(bad)],
    ):
        result = runner.invoke(app, [*args, "--output", str(output)])
        assert result.exit_code == 2 and "never-print" not in result.output
        if args[0] == "import":
            assert "line 2" in result.output
        assert output.read_text() == "keep"


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0, result.output
    assert result.output == f"EVALTRACE {version('evaltrace')}\n"


def test_version_terminal_badge(monkeypatch: pytest.MonkeyPatch) -> None:
    terminal = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr("evaltrace.cli.sys", SimpleNamespace(stdout=terminal))
    monkeypatch.delenv("NO_COLOR", raising=False)
    result = runner.invoke(app, ["version"], color=True)
    assert result.exit_code == 0 and "\x1b[" in result.output
    assert version("evaltrace") in result.output
    monkeypatch.setenv("NO_COLOR", "1")
    plain = runner.invoke(app, ["version"], color=True)
    assert plain.output == f"EVALTRACE {version('evaltrace')}\n"


def test_bash_completion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr("shellingham.detect_shell", lambda: ("bash", "/bin/bash"))
    shown = runner.invoke(app, ["--show-completion"], prog_name="evaltrace")
    assert shown.exit_code == 0, shown.output
    assert "_EVALTRACE_COMPLETE" in shown.output and "█" not in shown.output
    installed = runner.invoke(app, ["--install-completion"], prog_name="evaltrace")
    assert installed.exit_code == 0, installed.output
    assert "█" not in installed.output
    script = tmp_path / ".bash_completions" / "evaltrace.sh"
    assert script.read_text().strip() == shown.output.strip()


def test_project_init_pins_installed_evaltrace(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", "--project", str(tmp_path)])
    assert result.exit_code == 0, result.output
    workflow = tmp_path / ".github/workflows/evaltrace.yml"
    steps = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["check"][
        "steps"
    ]
    installs = [step["run"] for step in steps if "pip install" in step.get("run", "")]
    assert __version__ == version("evaltrace")
    assert installs == [f"python -m pip install evaltrace=={__version__}"]


def test_project_init_preserves_user_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    root = Path("new workspace")
    result = runner.invoke(app, ["init", "--project", str(root)])
    assert result.exit_code == 0, result.output
    policy = root / "evaltrace.yaml"
    workflow = root / ".github/workflows/evaltrace.yml"
    keep = root / "cassettes/.gitkeep"
    assert load_policy(policy) == Policy()
    assert list(keep.parent.iterdir()) == [keep] and keep.read_bytes() == b""
    config = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert config["on"] == ["pull_request"]
    check = config["jobs"]["check"]["steps"][-1]["run"]
    assert "evaltrace doctor" in check and "evaltrace diff" in check
    assert "examples/" not in check and "booking" not in check
    policy.write_text("max_loops: 7\n")
    workflow.write_text("custom workflow")
    keep.unlink()
    monkeypatch.chdir(root)
    for _ in range(2):
        assert runner.invoke(app, ["init", "--project"]).exit_code == 0
    assert Path("cassettes/.gitkeep").exists()
    assert load_policy().max_loops == 7
    assert Path(".github/workflows/evaltrace.yml").read_text() == "custom workflow"


def test_script_record_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    script = Path("custom agent.py")
    script.write_text("""
import asyncio
import sys
from pathlib import Path
from evaltrace.recorder import trace

@trace
async def transform(payload, request_id):
    with Path("live").open("a") as f:
        f.write("called")
    return [payload, False, None]

if __name__ == "__main__":
    assert sys.argv[1] == "--custom"
    print(asyncio.run(transform({"a/b": [{"x~y": 12}]}, sys.argv[2])))
    sys.exit(0)
""")
    path = "nested/path with spaces.json"
    args = [path, str(script), "--", "--custom", "first"]
    recorded = runner.invoke(app, ["record", *args])
    assert recorded.exit_code == 0, recorded.output
    (event,) = load_json(path).events
    assert event.tool_name == "transform"
    assert event.args == {"payload": {"a/b": [{"x~y": 12}]}, "request_id": "first"}
    replayed = runner.invoke(app, ["replay", *args])
    assert replayed.exit_code == 0 and replayed.output == recorded.output
    args[-1] = "second"
    assert runner.invoke(app, ["replay", *args]).exit_code == 1
    assert runner.invoke(app, ["replay", "--mode", "fuzzy", *args]).exit_code == 0
    script.write_text("raise SystemExit(0)")
    assert runner.invoke(app, ["replay", *args]).exit_code == 1
    assert Path("live").read_text() == "called"


def test_script_invalid_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("agent.py").write_text("raise AssertionError()")
    for args in (
        ["record", "agent.py", "agent.py"],
        ["record", ".", "agent.py"],
        ["record", "out.json", "absent.py"],
        ["replay", "absent.json", "agent.py"],
    ):
        assert runner.invoke(app, args).exit_code == 2
    assert not Path("out.json").exists()
    assert Path("agent.py").read_text() == "raise AssertionError()"


def test_compare_many_ranks_passing_candidates_first(
    baseline: str, repeated: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cheap = load_json(repeated)
    cheap.metadata.total_cost_usd = 0.001
    save_json(cheap, "loop.json")
    for name, cost, latency in [
        ("fast", 0.011, 10),
        ("slow", 0.009, 90),
        ("z", 0.009, 50),
        ("a", 0.009, 50),
    ]:
        run = load_json(baseline)
        run.metadata.total_cost_usd = cost
        run.events[0].latency_ms = latency
        save_json(run, f"{name}.json")

    files = ["loop.json", "fast.json", "slow.json", "z.json", "a.json"]
    args = ["compare-many", baseline, *files]
    terminal = runner.invoke(app, args)
    assert terminal.exit_code == 1, terminal.output
    assert terminal.output.count("BEST") == 1
    assert "1 BEST  a.json" in terminal.output
    assert "$0.009000" in terminal.output and "-10.00%" in terminal.output
    result = runner.invoke(app, [*args, "--format", "json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    assert data["passed"] is False and data["best_candidate"] == "a.json"
    rows = data["results"]
    assert [row["candidate"] for row in rows] == [
        "a.json",
        "z.json",
        "slow.json",
        "fast.json",
        "loop.json",
    ]
    assert rows[0]["passed"] and rows[0]["cost_delta_pct"] == -10
    assert rows[-1]["total_latency_ms"] == 300
    assert rows[-1]["total_cost_usd"] == 0.001
    assert rows[-1]["loop_count"] == 1 and not rows[-1]["passed"]
    assert "Loop:" in rows[-1]["failures"][0]


def test_compare_many_markdown_and_policy(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    run = load_json(candidate)
    run.metadata.model = "version|<2>"
    save_json(run, "new.json")
    args = ["compare-many", baseline, "new.json", baseline, "--format", "markdown"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.output.startswith("## EvalTrace leaderboard — PASS")
    assert f"| **1 BEST** | {baseline} |" in result.output
    assert "version&#124;&lt;2&gt;" in result.output
    assert "| PASS | $0.011000 | +10.00% | 90.00 | 0 |" in result.output
    Path("strict.yaml").write_text("max_cost_increase_pct: 5\n")
    failed = runner.invoke(
        app, [*args, "--policy", "strict.yaml", "--output", "rank.md"]
    )
    assert failed.exit_code == 1 and not failed.output
    assert "| FAIL | $0.011000" in Path("rank.md").read_text(encoding="utf-8")


def test_compare_many_no_winner_and_zero_baseline(
    baseline: str, candidate: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    free = load_json(baseline)
    free.metadata.total_cost_usd = 0
    save_json(free, "free.json")
    args = ["compare-many", "free.json", baseline, candidate]
    for fmt in ("terminal", "markdown"):
        result = runner.invoke(app, [*args, "--format", fmt])
        assert result.exit_code == 1
        assert "BEST" not in result.output and "from zero" in result.output
    result = runner.invoke(app, [*args, "--format", "json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    assert data["best_candidate"] is None
    assert all(row["cost_delta_pct"] is None for row in data["results"])


def test_compare_many_input_errors(baseline: str, tmp_path: Path) -> None:
    bad = tmp_path / "invalid.json"
    bad.write_text('{"unexpected": "private-canary"}')
    for paths in ([], [str(bad)], [str(tmp_path / "missing.json")]):
        result = runner.invoke(
            app, ["compare-many", baseline, *paths, "--format", "json"]
        )
        assert result.exit_code == 2
        assert "private-canary" not in result.output


@pytest.mark.parametrize(
    ("command", "fmt"),
    [
        (command, fmt)
        for command in ("diff", "run", "compare-many")
        for fmt in ("terminal", "markdown", "html", "json")
        if (command, fmt) != ("compare-many", "html")
    ],
)
def test_reports_mask_imported_traces(imported_traces, command: str, fmt: str) -> None:
    left, right, secrets = imported_traces
    if command == "run":
        left, right = left.parent, right.parent
    Path("evaltrace.yaml").rename("alternate.yaml")
    result = runner.invoke(
        app,
        [command, str(left), str(right), "--format", fmt, "--policy", "alternate.yaml"],
    )
    assert result.exit_code == 1, result.output
    assert "[REDACTED]" in result.output
    assert all(secret not in result.output for secret in secrets)
    if fmt == "json":
        assert json.loads(result.output)["passed"] is False


@pytest.mark.parametrize(
    "args",
    [
        ["inspect", "--full"],
        ["stats"],
        ["doctor", "--quiet"],
        ["export", "--format", "jsonl"],
        ["export", "--format", "mermaid"],
    ],
)
def test_imported_trace_diagnostics_hide_secrets(
    imported_traces, args: list[str]
) -> None:
    _, right, secrets = imported_traces
    result = runner.invoke(app, [*args, str(right)])
    assert result.exit_code == (1 if args[0] == "doctor" else 0), result.output
    assert result.output and all(secret not in result.output for secret in secrets)
    assert "newPass" in right.read_text()


def test_invalid_cassette_input_is_not_echoed(baseline: str, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"events": "sk-invalidInput"}')
    result = runner.invoke(app, ["diff", baseline, str(bad)])
    assert result.exit_code == 2 and "sk-invalidInput" not in result.output


def test_doctor_and_redact_preserve_numeric_data(baseline: str) -> None:
    cassette = load_json(baseline)
    event = cassette.events[0]
    event.id = "1234567890"
    event.args = {
        "timestamp": "1700000000",
        "created_ms": "1700000000123",
        "us": "1700000000123456",
        "ns": "1700000000123456789",
        "iso_offset": "2026-03-02T10:30:05.123-0500",
        "hash": "ab4155550199ac234567890123456789",
        "sdk_version": "123.456.7890",
        "versions": [
            "version 123.456.7890",
            "v415.555.0199",
            "1.415.555.0199",
            "v2.3.4-555-0199",
        ],
        "id": "12345678901",
        "uuid": "12345678-1234-4321-8123-123456789012",
        "date": "2025-01-23",
        "iso": "2025-01-23T12:34:56.1234567890Z",
        "metrics": [
            1700000000,
            1700000000123,
            123.4567890,
            "123.4567890",
            "123456.7890",
            "0.1234567890",
            "+1.1234567890",
            "123.456 7890",
        ],
    }
    event.result = "epoch=1700000000, elapsed=1700000000.0123, id=9876543210"
    save_json(cassette, baseline)
    checked = runner.invoke(app, ["doctor", baseline, "--quiet"])
    assert checked.exit_code == 0 and checked.output == ""
    redacted = runner.invoke(app, ["redact", baseline])
    assert redacted.exit_code == 0
    assert json.loads(redacted.output) == cassette.model_dump(mode="json")


@pytest.mark.parametrize(
    "phone",
    [
        "415-555-0100",
        "415.555.0100",
        "415 555 0100",
        "(415)555-0100",
        "+14155550100",
        "+1 (415) 555-0100",
        "+91-98765-43210",
        "555-0199",
    ],
)
def test_doctor_and_redact_keep_formatted_phone_and_secret_detection(
    baseline: str, phone: str
) -> None:
    cassette = load_json(baseline)
    cassette.events[0].result = {"contact": f"Call {phone}", "key": "sk-testKey123"}
    save_json(cassette, baseline)
    checked = runner.invoke(app, ["doctor", baseline])
    assert checked.exit_code == 1 and "potential PII (phone)" in checked.output
    assert "unredacted secret" in checked.output
    redacted = runner.invoke(app, ["redact", baseline])
    assert redacted.exit_code == 0
    assert json.loads(redacted.output)["events"][0]["result"] == {
        "contact": "Call [REDACTED]",
        "key": "[REDACTED]",
    }


def test_phone_field_disambiguates_numeric_string(baseline: str) -> None:
    cassette = load_json(baseline)
    cassette.events[0].args = {"phone": "4155550100", "id": "4155550100"}
    save_json(cassette, baseline)
    checked = runner.invoke(app, ["doctor", baseline])
    assert checked.exit_code == 0 and checked.output.count("potential PII (phone)") == 1
    redacted = runner.invoke(app, ["redact", baseline])
    assert json.loads(redacted.output)["events"][0]["args"] == {
        "phone": "[REDACTED]",
        "id": "4155550100",
    }


@pytest.mark.parametrize("fmt", ["terminal", "markdown", "html", "json"])
def test_diff_surfaces_and_optionally_gates_result_changes(
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    monkeypatch.chdir(tmp_path)
    cassette = load_json(baseline)
    event = cassette.events[0]
    event.result = {"status": "pending", "password": "oldPrivate"}
    save_json(cassette, baseline)
    event.result = {"status": "ready", "password": "newPrivate"}
    save_json(cassette, "new.json")
    args = ["diff", baseline, "new.json", "--format", fmt]
    default = runner.invoke(app, args)
    assert default.exit_code == 0
    Path("evaltrace.yaml").write_text("fail_on_result_change: true\n")
    gated = runner.invoke(app, args)
    assert gated.exit_code == 1
    for output in (default.output, gated.output):
        assert "pending" in output and "ready" in output and "/status" in output
        assert "[REDACTED]" in output and "Private" not in output
        if fmt == "json":
            data = json.loads(output)
            assert len(data["result_diffs"]) == 2 and data["arg_diffs"] == []
        else:
            assert "Result diffs" in output


def test_doctor_scans_json_inside_tracebacks_and_redacts_it(baseline: str) -> None:
    cassette = load_json(baseline)
    cassette.events[0].args = {"log": 'password=["thirdCanary", "fourthCanary"]'}
    cassette.events[0].error = "failed: " + json.dumps(
        {"data": [{"private_key": ["firstCanary", "secondCanary"]}]}
    )
    save_json(cassette, baseline)
    check = runner.invoke(app, ["doctor", baseline, "--quiet"])
    assert check.exit_code == 1 and "unredacted secret" in check.output
    assert "Canary" not in check.output
    assert runner.invoke(app, ["redact", baseline, "--in-place"]).exit_code == 0
    assert "Canary" not in Path(baseline).read_text(encoding="utf-8")
    check = runner.invoke(app, ["doctor", baseline, "--quiet"])
    assert check.exit_code == 0 and not check.output


@pytest.mark.parametrize("command", ["record", "replay"])
def test_script_errors_do_not_print_traceback_secrets(
    tmp_path: Path, command: str
) -> None:
    from evaltrace.schema import Cassette

    script = tmp_path / "agent.py"
    script.write_text("raise RuntimeError('Bearer privateCanary')", encoding="utf-8")
    path = tmp_path / "empty.json"
    save_json(Cassette(), path)
    failed = runner.invoke(app, [command, str(path), str(script)])
    assert failed.exit_code == 1 and "Agent script failed" in failed.output
    assert "privateCanary" not in failed.output


@pytest.mark.parametrize("fmt", ["terminal", "markdown", "html", "json"])
def test_error_only_diff_is_redacted_and_fails(
    baseline: str, tmp_path: Path, fmt: str
) -> None:
    data = load_json(baseline)
    data.events[0].result = None
    save_json(data, baseline)
    candidate = tmp_path / "failed.json"
    data.events[0].error = "TimeoutError: Bearer secretCanary"
    save_json(data, candidate)
    check = runner.invoke(app, ["diff", baseline, str(candidate), "--format", fmt])
    assert check.exit_code == 1
    assert "secretCanary" not in check.output
    assert "TimeoutError" in check.output and "[REDACTED]" in check.output
    if fmt == "json":
        assert len(json.loads(check.output)["error_diffs"]) == 1
    else:
        assert "Error diffs" in check.output


def test_outputs_cannot_overwrite_inputs(
    baseline: str, candidate: str, tmp_path: Path
) -> None:
    original = Path(baseline).read_bytes()
    alias = tmp_path / "alias.json"
    alias.hardlink_to(baseline)
    other = tmp_path / "suite"
    save_json(load_json(candidate), other / "before.json")
    policy = tmp_path / "policy.yaml"
    policy.write_text("max_loops: 5")
    for command, output in [
        (["diff", baseline, candidate], baseline),
        (["diff", candidate, baseline], str(alias)),
        (["diff", baseline, candidate, "--policy", str(policy)], str(policy)),
        (["compare-many", candidate, baseline], baseline),
        (["run", str(tmp_path), str(other)], baseline),
        (["export", baseline, "--format", "jsonl"], baseline),
        (["merge", candidate, baseline], baseline),
        (["import", baseline], baseline),
    ]:
        check = runner.invoke(app, [*command, "--output", output])
        assert check.exit_code == 2 and "separate" in check.output, check.output
        assert Path(baseline).read_bytes() == original
        assert policy.read_text() == "max_loops: 5"


def test_failed_script_preserves_existing_recording(
    baseline: str, tmp_path: Path
) -> None:
    original = Path(baseline).read_bytes()
    script = tmp_path / "agent.py"
    for code in (
        "import missing_module_133",
        "from evaltrace import trace\n@trace\ndef f(): return 42\nf()\nraise RuntimeError()",
    ):
        script.write_text(code)
        assert runner.invoke(app, ["record", baseline, str(script)]).exit_code == 1
        assert Path(baseline).read_bytes() == original


@pytest.mark.parametrize("fmt", ["otel", "jsonl"])
def test_cli_trace_formats_roundtrip_and_collision(
    baseline: str, tmp_path: Path, fmt: str
) -> None:
    output = tmp_path / "sub" / "trace.json"
    restored = tmp_path / "restored.json"
    args = ["export", baseline, "--format", fmt]
    stdout = runner.invoke(app, args)
    assert stdout.exit_code == 0, stdout.output
    saved = runner.invoke(app, [*args, "--output", str(output)])
    assert saved.exit_code == 0 and not saved.output
    assert output.read_text(encoding="utf-8") == stdout.output
    if fmt == "otel":
        assert "resourceSpans" in json.loads(stdout.output)
    imported = ["import", str(output), "--format", fmt]
    result = runner.invoke(app, [*imported, "--output", str(restored)])
    assert result.exit_code == 0, result.output
    assert load_json(restored) == load_json(baseline)
    for command in (args, imported):
        source = Path(command[1])
        original = source.read_bytes()
        alias = tmp_path / (command[0] + ".json")
        alias.hardlink_to(source)
        for target in (source, alias):
            blocked = runner.invoke(app, [*command, "--output", str(target)])
            assert blocked.exit_code == 2 and "separate" in blocked.output
            assert target.read_bytes() == original


def test_otel_import_invalid_preserves_destination(tmp_path: Path) -> None:
    source = tmp_path / "invalid.json"
    source.write_text(
        json.dumps(
            [
                {
                    "tool_name": "sk-sensitive",
                    "startTimeUnixNano": "100",
                    "endTimeUnixNano": "99",
                }
            ]
        )
    )
    target = tmp_path / "existing.json"
    target.write_text("original")
    result = runner.invoke(
        app, ["import", str(source), "--format", "otel", "--output", str(target)]
    )
    assert result.exit_code == 2 and "sk-sensitive" not in result.output
    assert target.read_text() == "original"


def test_update_baseline_preview_cancel_and_accept(suite: list[str]) -> None:
    old, new = Path("old"), Path("new")
    (old / "retired.json").write_bytes((old / "large.json").read_bytes())
    (new / "sk-newCandidate.json").write_bytes((new / "small.json").read_bytes())
    Path("strict.yaml").write_text("fail_on_argument_change: true")
    args = ["update-baseline", *suite[1:], "--policy", "strict.yaml"]
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    for extra, answer in [(["--dry-run"], "y\n"), ([], "n\n"), ([], "\n")]:
        result = runner.invoke(app, [*args, *extra], input=answer)
        assert result.exit_code == 0, result.output
        assert all(
            value in result.output
            for value in ("New: 1", "Updated: 1", "Unchanged: 1", "Policy-failing: 1")
        )
        assert "sk-newCandidate" not in result.output
        assert {p.name: p.read_bytes() for p in old.iterdir()} == before
    stamp = (old / "large.json").stat().st_mtime_ns
    result = runner.invoke(app, args, input="y\n")
    assert result.exit_code == 0 and "Promoted 2" in result.output
    for source in new.glob("*.json"):
        assert (old / source.name).read_bytes() == source.read_bytes()
    assert (old / "large.json").stat().st_mtime_ns == stamp
    assert (old / "retired.json").read_bytes() == before["retired.json"]
    again = runner.invoke(app, args)
    assert again.exit_code == 0 and "Unchanged: 3" in again.output


def test_update_baseline_yes_and_preflight(suite: list[str]) -> None:
    args = ["update-baseline", "fresh", "new", "--yes"]
    bad = Path("new/sk-privateFile.json")
    bad.write_text('{"password":"privateValue"}')
    result = runner.invoke(app, args)
    assert result.exit_code == 2 and not Path("fresh").exists()
    assert "privateValue" not in result.output and "privateFile" not in result.output
    bad.unlink()
    accepted = runner.invoke(app, args)
    assert accepted.exit_code == 0 and "New: 2" in accepted.output
    assert Path("fresh/small.json").read_bytes() == Path("new/small.json").read_bytes()
    assert runner.invoke(app, ["update-baseline", "new", "new", "--yes"]).exit_code == 2
    shared = Path("fresh/small.json")
    shared.unlink()
    shared.hardlink_to(Path("new/small.json"))
    assert runner.invoke(app, args).exit_code == 2


def test_update_baseline_changed_during_prompt(suite: list[str], monkeypatch) -> None:
    def replace_candidate(*args, **kwargs):
        Path("new/large.json").write_text("changed")
        return True

    monkeypatch.setattr("typer.confirm", replace_candidate)
    before = Path("old/small.json").read_bytes()
    result = runner.invoke(app, ["update-baseline", *suite[1:]])
    assert result.exit_code == 2 and Path("old/small.json").read_bytes() == before


def test_prune_references_redaction_and_confirmation(
    baseline: str, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    folder = Path("cassettes")
    for name in (
        "referenced",
        "workflow",
        "test_auto[42]",
        "orphan",
        "nested/tenant-123",
        "sk-privateFile",
    ):
        save_json(load_json(baseline), folder / f"{name}.json")
    (folder / "unrelated.json").write_text("{}")
    (folder / "invalid.json").write_text("invalid")
    Path("spec").mkdir()
    Path("spec/test_agent.py").write_text(
        'def test_auto(evaltrace_cassette):\n    replay("cassettes/referenced.json")'
    )
    Path(".github/workflows").mkdir(parents=True)
    Path(".github/workflows/quality.yml").write_text(
        "run: evaltrace doctor cassettes/workflow.json"
    )
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['tenant-[0-9]+']")
    args = ["prune", str(folder), "--tests-dir", "spec"]
    before = set(folder.rglob("*.json"))
    for extra, answer in [([], "y\n"), (["--dry-run"], "y\n"), (["--delete"], "n\n")]:
        result = runner.invoke(app, [*args, *extra], input=answer)
        assert result.exit_code == 0, result.output
        assert "orphan.json" in result.output and "nested/[REDACTED]" in result.output
        assert "Potentially orphaned cassettes: 3" in result.output
        assert all(
            name not in result.output
            for name in (
                "referenced",
                "workflow",
                "test_auto",
                "privateFile",
                "tenant-123",
                "unrelated",
                "invalid",
            )
        )
        assert set(folder.rglob("*.json")) == before
    assert (
        runner.invoke(app, [*args, "--delete", "--dry-run"], input="y\n").exit_code == 2
    )
    confirmed = runner.invoke(app, [*args, "--delete"], input="y\n")
    assert confirmed.exit_code == 0, confirmed.output
    assert before - set(folder.rglob("*.json")) == {
        folder / "orphan.json",
        folder / "nested/tenant-123.json",
        folder / "sk-privateFile.json",
    }


def test_prune_rechecks_references_before_deleting(
    baseline: str, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("tests").mkdir()
    target = Path("cassettes/orphan.json")
    save_json(load_json(baseline), target)

    def add_reference(*args, **kwargs):
        Path("tests/test_use.py").write_text('replay("orphan.json")')
        return True

    monkeypatch.setattr("typer.confirm", add_reference)
    result = runner.invoke(app, ["prune", "cassettes", "--delete"])
    assert result.exit_code == 2 and target.exists()


def test_prune_protects_workflow_suites_and_globs(
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".github/workflows").mkdir(parents=True)
    Path(".github/workflows/test.yaml").write_text(
        "run: evaltrace run cassettes/old cassettes/new\n"
        "baseline_dir: cassettes/golden\n"
        "run: evaltrace doctor cassettes/group/*.json\n"
    )
    for folder in ("old", "new", "golden", "group", "unused"):
        save_json(load_json(baseline), f"cassettes/{folder}/test.json")
    result = runner.invoke(app, ["prune", "cassettes"])
    assert result.exit_code == 0, result.output
    assert "Potentially orphaned cassettes: 1" in result.output
    assert "unused/test.json" in result.output
