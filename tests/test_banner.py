import io
import re
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evaltrace.banner import TAGLINE, print_banner
from evaltrace.cli import app
from evaltrace.diff import diff_cassettes
from evaltrace.formatters import format_github_markdown, format_html
from evaltrace.schema import load_json

runner = CliRunner()


def test_banner_ansi_only_on_color_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    def render(tty: bool) -> str:
        stream = io.StringIO()
        monkeypatch.setattr(stream, "isatty", lambda: tty)
        monkeypatch.setattr(sys, "stdout", stream)
        print_banner()
        return stream.getvalue()

    monkeypatch.delenv("NO_COLOR", raising=False)
    plain = render(False)
    colored = render(True)
    assert "\x1b" not in plain
    assert "\x1b[1;" in colored and "\x1b[0m" in colored
    assert re.sub(r"\x1b\[[0-9;]+m", "", colored) == plain
    for value in ("", "1"):
        monkeypatch.setenv("NO_COLOR", value)
        assert render(True) == plain


@pytest.mark.parametrize("args", [[], ["--help"], ["init"]])
def test_banner_entry_points(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.output.startswith("█")
    assert result.output.count(TAGLINE) == 1
    assert "\x1b" not in result.output
    assert ("Created evaltrace.yaml" if args == ["init"] else "Usage:") in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["--no-banner"],
        ["--no-banner", "--help"],
        ["--help", "--no-banner"],
        ["--no-banner", "init"],
    ],
)
def test_no_banner(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert TAGLINE not in result.output and "█" not in result.output
    assert ("Created evaltrace.yaml" if "init" in args else "Usage:") in result.output


@pytest.mark.parametrize("output", ["markdown", "html"])
def test_clean_diff_stdout(
    output: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    samples = Path(__file__).resolve().parents[1] / "examples" / "cassettes"
    baseline, candidate = samples / "baseline.json", samples / "candidate.json"
    report = diff_cassettes(load_json(baseline), load_json(candidate))
    render = format_html if output == "html" else format_github_markdown
    result = runner.invoke(
        app, ["diff", str(baseline), str(candidate), "--format", output]
    )
    assert result.exit_code == 0, result.output
    assert result.output == render(report) + "\n"


def test_clean_proxy_stdout() -> None:
    message = b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from evaltrace.cli import app; app()",
            "proxy",
            "--",
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
        ],
        input=message,
        capture_output=True,
        timeout=60,
        check=True,
    )
    assert result.stdout == message
