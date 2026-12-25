import re
import shlex
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.schema import load_json, save_json


def test_pre_commit_manifest() -> None:
    manifest = Path(__file__).resolve().parents[1] / ".pre-commit-hooks.yaml"
    hooks = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    hook = next(item for item in hooks if item["id"] == "evaltrace-doctor")
    assert hook["language"] == "python"
    assert shlex.split(hook["entry"]) == ["evaltrace", "doctor", "--quiet", "--"]
    files = re.compile(hook["files"])
    assert files.search("cassettes/one.json")
    assert files.search("tests/cassettes/nested/two files.json")
    assert not files.search("config.json")
    assert not files.search("other-cassettes/one.json")
    assert not files.search("cassettes/log.jsonl")


def test_doctor_quiet(
    baseline: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    args = ["doctor", "--quiet", "--"]
    clean = runner.invoke(app, [*args, baseline])
    assert clean.exit_code == 0 and clean.output == ""

    cassette = load_json(baseline)
    cassette.events[0].result = "person@example.org"
    save_json(cassette, "warning.json")
    warning = runner.invoke(app, ["doctor", "warning.json", "--quiet"])
    assert warning.exit_code == 0
    assert "warning.json: Warning: potential PII" in warning.output
    assert "person@example.org" not in warning.output

    cassette.events[0].result = {"token": "sensitive"}
    save_json(cassette, "unsafe file.json")
    Path("invalid.json").write_text('{"unexpected":"sensitive"}')
    result = runner.invoke(
        app,
        [
            *args,
            "invalid.json",
            baseline,
            "warning.json",
            "unsafe file.json",
            "missing.json",
        ],
    )
    assert result.exit_code == 1
    assert "invalid.json: Schema error" in result.output
    assert "warning.json: Warning" in result.output
    assert "unsafe file.json: Potential unredacted secret" in result.output
    assert "missing.json: Cannot read cassette" in result.output
    for text in (
        baseline,
        "Events:",
        "Total cost",
        "Total latency",
        "sensitive",
        "person@example.org",
    ):
        assert text not in result.output
