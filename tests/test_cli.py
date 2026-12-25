from pathlib import Path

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
