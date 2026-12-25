import re
from collections.abc import Iterator
from enum import Enum
from math import fsum
from pathlib import Path

import typer
import yaml
from pydantic import JsonValue, ValidationError

from .banner import print_banner
from .diff import Policy, diff_cassettes, load_policy
from .formatters import (
    format_github_markdown,
    format_html,
    format_terminal,
    format_json,
    format_suite_terminal,
    format_suite_markdown,
    format_suite_html,
    format_stats,
)
from .suite import collect_stats, compare_suite
from .mcp_proxy import run_proxy
from .policy import project_policy
from .schema import load_json

app = typer.Typer(rich_markup_mode=None)


class OutputFormat(str, Enum):
    terminal = "terminal"
    markdown = "markdown"
    html = "html"
    json = "json"


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    no_banner: bool = typer.Option(
        False, "--no-banner", help="Hide the EvalTrace banner."
    ),
    show_help: bool = typer.Option(False, "--help", help="Show this message and exit."),
) -> None:
    """Replay agent tool calls deterministically and detect regressions."""
    # Handle root help here so --no-banner works in either option order.
    help_requested = show_help or ctx.invoked_subcommand is None
    if not no_banner and (help_requested or ctx.invoked_subcommand == "init"):
        print_banner()
    if help_requested:
        typer.echo(ctx.get_help())
        raise typer.Exit()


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


def _write_report(content: str, output: Path | None, passed: bool) -> None:
    if output is None:
        typer.echo(content)
    else:
        try:
            output.write_text(content, encoding="utf-8")
        except OSError as exc:
            typer.echo(f"Cannot write report: {exc}", err=True)
            raise typer.Exit(2) from exc
    raise typer.Exit(0 if passed else 1)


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
    try:
        report = diff_cassettes(
            load_json(baseline),
            load_json(candidate),
            load_policy(policy) if policy else project_policy(),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot compare cassettes: {exc}", err=True)
        raise typer.Exit(2) from exc
    render = {
        OutputFormat.terminal: format_terminal,
        OutputFormat.markdown: format_github_markdown,
        OutputFormat.html: format_html,
        OutputFormat.json: format_json,
    }[format]
    _write_report(render(report), output, report.passed)


@app.command()
def run(
    baseline_dir: Path,
    candidate_dir: Path,
    policy: Path | None = typer.Option(
        None, help="Defaults to evaltrace.yaml if present."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Write the report to a file instead of stdout."
    ),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format"),
) -> None:
    """Compare JSON files by name. A missing pair or failed policy exits 1."""
    try:
        report = compare_suite(
            baseline_dir,
            candidate_dir,
            load_policy(policy) if policy else project_policy(),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot compare suite: {exc}", err=True)
        raise typer.Exit(2) from exc
    render = {
        OutputFormat.terminal: format_suite_terminal,
        OutputFormat.markdown: format_suite_markdown,
        OutputFormat.html: format_suite_html,
        OutputFormat.json: format_json,
    }[format]
    _write_report(render(report), output, report.passed)


@app.command()
def stats(cassette_or_dir: Path) -> None:
    """Summarize tool usage, latency, token cost, and loops across cassettes."""
    try:
        usage = collect_stats(cassette_or_dir, project_policy())
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot summarize cassettes: {exc}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(format_stats(usage))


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
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot run proxy: {exc}", err=True)
        raise typer.Exit(2) from exc
    raise typer.Exit(status)


_CREDENTIAL_FIELD = re.compile(
    r"(?:^|[_-])(?:api[_-]?key|(?:access|refresh|auth|id)?[_-]?token|"
    r"authorization|password|(?:client[_-]?)?secret|private[_-]?key)$",
    re.I,
)
_CREDENTIAL = re.compile(
    r"\b(?:sk-[\w-]+|gh[pousr]_[\w]+|github_pat_[\w]+|AKIA[A-Z0-9]{16}|"
    r"eyJ[\w-]+\.[\w-]+\.[\w-]+|Bearer\s+[\w.~+/=-]+)|"
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|"
    r"""\b(?:api[_-]?key|(?:access|refresh|auth)?[_-]?token|password|secret)["']?\s*[:=]\s*["']?[\w.+/=-]+""",
    re.I,
)
_PII = {
    "email": re.compile(r"\b[\w.%+-]+@[\w.-]+\.[a-zA-Z]{2,}\b"),
    "SSN": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "phone": re.compile(
        r"(?<!\w)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}\b"
    ),
}


def _scan(
    value: JsonValue, patterns: tuple[re.Pattern[str], ...], path: str = "$"
) -> Iterator[tuple[str, str]]:
    """Use positions for arbitrary JSON keys so diagnostics never expose key text."""
    if isinstance(value, dict):
        for index, (key, item) in enumerate(value.items()):
            field = (
                f"{path}.{key}"
                if path in ("$", "$.metadata")
                or re.fullmatch(r"\$\.events\[\d+\]", path)
                else f"{path}[field {index + 1}]"
            )
            yield from _scan(key, patterns, f"{field} (key)")
            if _CREDENTIAL_FIELD.search(key) and item not in (None, "", "[REDACTED]"):
                yield "secret", field
            else:
                yield from _scan(item, patterns, field)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _scan(item, patterns, f"{path}[{index}]")
    elif isinstance(value, str):
        if _CREDENTIAL.search(value) or any(
            pattern.search(value) for pattern in patterns
        ):
            yield "secret", path
        for kind, pattern in _PII.items():
            if pattern.search(value):
                yield kind, path


@app.command()
def doctor(cassette_path: Path) -> None:
    """Validate a cassette, summarize tool calls, and flag sensitive data."""
    try:
        cassette = load_json(cassette_path)
    except ValidationError as exc:
        # Pydantic's default messages can include raw input and user-supplied keys.
        for error in exc.errors(
            include_input=False, include_context=False, include_url=False
        ):
            typer.echo(f"Schema error: {error['type']}", err=True)
        raise typer.Exit(1) from exc
    except OSError as exc:
        typer.echo(f"Cannot read cassette: {exc.strerror}", err=True)
        raise typer.Exit(1) from exc

    try:
        patterns = project_policy().patterns
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(
            "Cannot validate evaltrace.yaml. Check policy fields and redaction patterns.",
            err=True,
        )
        raise typer.Exit(1) from exc

    events = cassette.events
    typer.echo(f"Events: {len(events)}")
    typer.echo(f"Unique tools: {len({event.tool_name for event in events})}")
    typer.echo(f"Total cost: ${cassette.metadata.total_cost_usd:.6f}")
    typer.echo(f"Total latency: {fsum(event.latency_ms for event in events):.2f} ms")

    secrets = 0
    warnings = 0
    for kind, path in _scan(cassette.model_dump(mode="json"), patterns):
        if kind == "secret":
            secrets += 1
            typer.echo(f"Potential unredacted secret at {path}")
        else:
            warnings += 1
            typer.echo(f"Warning: potential PII ({kind}) at {path}")
    if secrets:
        raise typer.Exit(1)
    if not warnings:
        typer.echo("No potential secrets or PII detected.")
