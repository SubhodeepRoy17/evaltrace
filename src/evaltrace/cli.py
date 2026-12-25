from enum import Enum
from pathlib import Path

import typer
import yaml

from .diff import Policy, diff_cassettes, load_policy
from .formatters import format_github_markdown, format_html, format_terminal
from .mcp_proxy import run_proxy
from .schema import load_json

app = typer.Typer()


class OutputFormat(str, Enum):
    terminal = "terminal"
    markdown = "markdown"
    html = "html"


@app.callback()
def main() -> None:
    """Replay agent tool calls deterministically and detect regressions."""


@app.command()
def init() -> None:
    """Create a starter evaltrace.yaml without overwriting existing settings."""
    path = Path("evaltrace.yaml")
    try:
        with path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(Policy().model_dump(), stream, sort_keys=False)
    except OSError as exc:
        typer.echo(f"Cannot create {path}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Created {path}")


@app.command()
def diff(
    baseline: Path,
    candidate: Path,
    policy: Path | None = typer.Option(
        None, help="Defaults to evaltrace.yaml if present."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Write the report to a file instead of stdout."
    ),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format"),
) -> None:
    """Compare cassettes and exit 1 for policy violations."""
    if policy is None and Path("evaltrace.yaml").exists():
        policy = Path("evaltrace.yaml")
    try:
        report = diff_cassettes(
            load_json(baseline),
            load_json(candidate),
            load_policy(policy) if policy else None,
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot compare cassettes: {exc}", err=True)
        raise typer.Exit(2) from exc
    render = {
        OutputFormat.terminal: format_terminal,
        OutputFormat.markdown: format_github_markdown,
        OutputFormat.html: format_html,
    }[format]
    content = render(report)
    if output is None:
        typer.echo(content)
    else:
        try:
            output.write_text(content, encoding="utf-8")
        except OSError as exc:
            typer.echo(f"Cannot write report: {exc}", err=True)
            raise typer.Exit(2) from exc
    raise typer.Exit(0 if report.passed else 1)


@app.command()
def proxy(
    command: list[str] = typer.Argument(
        ..., help="Server command and arguments after --"
    ),
    record: Path | None = typer.Option(None, "--record"),
    replay: Path | None = typer.Option(None, "--replay"),
) -> None:
    """Forward MCP stdio, optionally recording or replaying tool calls."""
    if record is not None and replay is not None:
        raise typer.BadParameter("Choose only one of --record and --replay.")
    try:
        status = run_proxy(command, record_path=record, replay_path=replay)
    except (OSError, ValueError) as exc:
        typer.echo(f"Cannot run proxy: {exc}", err=True)
        raise typer.Exit(2) from exc
    raise typer.Exit(status)
