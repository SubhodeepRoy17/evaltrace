import json
import os
import sys
import time
from enum import Enum
from importlib.metadata import version as package_version
from pathlib import Path

import typer
import yaml
from pydantic import ValidationError

from .adapters import (
    JsonlError,
    export_jsonl,
    export_mermaid,
    export_otel,
    import_jsonl,
    import_otel,
    merge_cassettes,
)
from .agent import run_script
from .banner import print_banner
from .diff import diff_cassettes, load_policy
from .formatters import (
    format_github_markdown,
    format_html,
    format_inspect,
    format_json,
    format_leaderboard_markdown,
    format_leaderboard_terminal,
    format_stats,
    format_suite_html,
    format_suite_markdown,
    format_suite_terminal,
    format_terminal,
)
from .hygiene import apply_updates, orphan_candidates, plan_updates
from .mcp_proxy import MissingLifecycleError, run_proxy
from .policy import project_policy
from .privacy import Redactor, sanitize, scan
from .project import initialize
from .recorder import record
from .replayer import CassetteMismatchError, InjectedFault, replay
from .schema import _replace_file, load_json
from .suite import collect_stats, compare_many, compare_suite

app = typer.Typer(rich_markup_mode=None, add_completion=True)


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
    if (
        ctx.invoked_subcommand is None
        and not show_help
        and sys.stdin.isatty()
        and sys.stdout.isatty()
        and not os.environ.get("CI")
        and os.getenv("TERM") != "dumb"
    ):
        from .workspace import launch

        launch(show_brand=not no_banner)
        raise typer.Exit()

    # Handle root help here so --no-banner works in either option order.
    help_requested = show_help or ctx.invoked_subcommand is None
    if not no_banner and (help_requested or ctx.invoked_subcommand == "init"):
        print_banner()
    if help_requested:
        typer.echo(ctx.get_help())
        raise typer.Exit()


@app.command()
def init(
    project: bool = typer.Option(
        False, "--project", help="Also create cassettes/ and a pull request workflow."
    ),
    directory: Path = typer.Argument(Path("."), help="Target project directory."),
) -> None:
    """Create a policy or scaffold a project without overwriting files."""
    safe = Redactor(())
    try:
        created = initialize(directory, project=project)
    except FileExistsError as exc:
        typer.echo(
            f"Already exists: {safe.text(str(exc.filename))}. Keeping existing file.",
            err=True,
        )
        raise typer.Exit(1) from exc
    except OSError as exc:
        typer.echo(
            f"Cannot initialize {safe.text(str(directory))}: {exc.strerror}", err=True
        )
        raise typer.Exit(1) from exc
    for name in created:
        typer.echo(f"Created {safe.text(str(directory / name))}")
    if not created:
        typer.echo("Project already initialized.")


@app.command("record")
def record_agent(
    cassette: Path = typer.Argument(..., dir_okay=False),
    script: Path = typer.Argument(..., exists=True, dir_okay=False),
    arguments: list[str] | None = typer.Argument(None),
) -> None:
    """Record @trace calls in a Python script. Pass script options after --."""
    if cassette.exists() and cassette.samefile(script):
        raise typer.BadParameter("The cassette and script must be different files.")
    try:
        with record(cassette.resolve()):
            run_script(script, arguments or [])
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo("Cannot record. Check paths and input files.", err=True)
        raise typer.Exit(2) from exc
    except (Exception, SystemExit) as exc:
        _script_failure(exc)


def _script_failure(exc: BaseException) -> None:
    # Tracebacks can include the source line, local variables and credentials.
    if isinstance(exc, SystemExit) and isinstance(exc.code, int):
        raise exc
    typer.echo("Agent script failed.", err=True)
    raise typer.Exit(1) from None


class ReplayMode(str, Enum):
    strict = "strict"
    fuzzy = "fuzzy"


class FaultType(str, Enum):
    timeout = "timeout"
    rate_limit = "rate_limit"
    runtime_error = "runtime_error"


@app.command("replay")
def replay_agent(
    cassette: Path = typer.Argument(..., dir_okay=False),
    script: Path = typer.Argument(..., exists=True, dir_okay=False),
    arguments: list[str] | None = typer.Argument(None),
    mode: ReplayMode = typer.Option(ReplayMode.strict, "--mode"),
    fault_tool: str | None = typer.Option(
        None,
        "--fault-tool",
        help="Override policy faults for this replay with one tool name.",
    ),
    fault_type: FaultType | None = typer.Option(
        None, "--fault-type", help="Inject this error on every matching call."
    ),
) -> None:
    """Run a Python script with saved @trace responses."""
    if (fault_tool is None) != (fault_type is None):
        raise typer.BadParameter("Use --fault-tool and --fault-type together.")
    rules = None
    if fault_tool is not None and fault_type is not None:
        if not fault_tool.strip():
            raise typer.BadParameter("--fault-tool cannot be blank.")
        rules = [{"tool_name": fault_tool, "error_type": fault_type.value}]
    try:
        with replay(cassette, mode=mode.value, fault_rules=rules):
            run_script(script, arguments or [])
    except (CassetteMismatchError, InjectedFault) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo("Cannot replay. Check paths and input files.", err=True)
        raise typer.Exit(2) from exc
    except (Exception, SystemExit) as exc:
        _script_failure(exc)


def _input_error(exc: Exception) -> str:
    if isinstance(exc, (ValidationError, yaml.YAMLError)):
        return "Check cassette and policy fields."
    if isinstance(exc, OSError):
        return exc.strerror or "File unavailable."
    return str(exc) if type(exc) is ValueError else "Invalid input."


def _check_output(output: Path | None, *inputs: Path) -> None:
    """Reject input aliases, including hard links, before writing output."""
    if output is None or not output.exists():
        return
    for source in inputs:
        if source.exists() and output.samefile(source):
            raise typer.BadParameter("Output must be separate from the input files.")


def _write_report(content: str, output: Path | None, passed: bool) -> None:
    if output is None:
        typer.echo(content)
    else:
        try:
            _replace_file(output, content)
        except OSError as exc:
            typer.echo("Cannot write report. Check paths and input files.", err=True)
            raise typer.Exit(2) from exc
    raise typer.Exit(0 if passed else 1)


@app.command()
def diff(
    baseline: Path,
    candidate: Path,
    watch: bool = typer.Option(
        False, "--watch", help="Refresh the terminal diff on file changes."
    ),
    policy: Path | None = typer.Option(
        None, help="Defaults to evaltrace.yaml if present."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Write the report to a file instead of stdout."
    ),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format"),
) -> None:
    """Compare cassettes and exit 1 for policy violations."""
    if watch:
        if output is not None or format != OutputFormat.terminal:
            raise typer.BadParameter("--watch requires terminal output to stdout.")
        _watch(baseline, candidate, policy)
        return
    try:
        _check_output(output, baseline, candidate, policy or Path("evaltrace.yaml"))
        report = diff_cassettes(
            load_json(baseline),
            load_json(candidate),
            load_policy(policy) if policy else project_policy(),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo("Cannot compare cassettes. Check paths and input files.", err=True)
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
        _check_output(output, policy or Path("evaltrace.yaml"))
        if output is not None and output.exists():
            for directory in (baseline_dir, candidate_dir):
                _check_output(output, *directory.glob("*.json"))
        report = compare_suite(
            baseline_dir,
            candidate_dir,
            load_policy(policy) if policy else project_policy(),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot compare suite: {_input_error(exc)}", err=True)
        raise typer.Exit(2) from exc
    render = {
        OutputFormat.terminal: format_suite_terminal,
        OutputFormat.markdown: format_suite_markdown,
        OutputFormat.html: format_suite_html,
        OutputFormat.json: format_json,
    }[format]
    _write_report(render(report), output, report.passed)


@app.command("update-baseline")
def update_baseline(
    baseline_dir: Path,
    candidate_dir: Path,
    policy: Path | None = typer.Option(
        None, "--policy", help="Defaults to evaltrace.yaml if present."
    ),
    yes: bool = typer.Option(
        False, "--yes", help="Accept all changes, including policy failures."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview without writing or prompting."
    ),
) -> None:
    """Review and promote new or changed candidate cassettes by filename."""
    try:
        _check_output(baseline_dir, candidate_dir)
        rules = load_policy(policy) if policy else project_policy()
        updates = plan_updates(baseline_dir, candidate_dir, rules)
        for item in updates:
            _check_output(item.target, item.source, policy or Path("evaltrace.yaml"))
        new = sum(item.before is None for item in updates)
        changed = sum(item.changed for item in updates)
        failed = sum(item.failed for item in updates)
        typer.echo(
            f"New: {new}  Updated: {changed - new}  Unchanged: {len(updates) - changed}  Policy-failing: {failed}"
        )
        if dry_run or not changed:
            typer.echo("No files written.")
            return
        if not yes and not typer.confirm(
            "Promote all changes, including any policy failures?", default=False
        ):
            typer.echo("Cancelled. No files written.")
            return
        apply_updates(updates)
        typer.echo(f"Promoted {changed} cassette(s).")
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
        typer.echo(
            "Cannot update baseline. Check directories, file aliases, cassette data and policy.",
            err=True,
        )
        raise typer.Exit(2) from exc


@app.command()
def prune(
    cassette_dir: Path,
    tests_dir: Path = typer.Option(Path("tests"), "--tests-dir"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview only (default)."),
    delete: bool = typer.Option(
        False, "--delete", help="Prompt before deleting listed cassettes."
    ),
) -> None:
    """List possible orphan cassettes using static test and workflow references."""
    if dry_run and delete:
        raise typer.BadParameter("Choose --dry-run or --delete.")
    try:
        safe = Redactor(project_policy().patterns)
        orphans = orphan_candidates(cassette_dir, tests_dir)
        typer.echo(f"Potentially orphaned cassettes: {len(orphans)}")
        for path in sorted(orphans):
            relative = path.relative_to(cassette_dir)
            # Match anchored custom patterns against stems and path components too.
            parts = [safe.text(part) for part in relative.parent.parts]
            parts.append(safe.text(safe.text(relative.stem) + relative.suffix))
            label = safe.text("/".join(parts))
            typer.echo("  " + "".join(c if c.isprintable() else " " for c in label))
        if not orphans or not delete:
            typer.echo("Dry run. No files deleted.")
            return
        if not typer.confirm(
            "Dynamic references may be missed. Delete the listed cassettes?",
            default=False,
        ):
            typer.echo("Cancelled. No files deleted.")
            return
        if orphans != orphan_candidates(cassette_dir, tests_dir):
            raise ValueError("Review changed")
        for path in orphans:
            path.unlink()
        typer.echo(f"Deleted {len(orphans)} cassette(s).")
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as exc:
        typer.echo(
            "Cannot prune. Check the directories, policy and files for changes.",
            err=True,
        )
        raise typer.Exit(2) from exc


class LeaderboardFormat(str, Enum):
    terminal = "terminal"
    markdown = "markdown"
    json = "json"


@app.command("compare-many")
def compare_many_command(
    baseline: Path,
    candidates: list[Path] = typer.Argument(..., help="Candidate cassette files."),
    policy: Path | None = typer.Option(
        None, "--policy", help="Defaults to evaltrace.yaml if present."
    ),
    format: LeaderboardFormat = typer.Option(LeaderboardFormat.terminal, "--format"),
    output: Path | None = typer.Option(
        None, "--output", help="Write the report to a file instead of stdout."
    ),
) -> None:
    """Rank candidates against one baseline by policy, cost, and latency."""
    try:
        _check_output(output, baseline, *candidates, policy or Path("evaltrace.yaml"))
        report = compare_many(
            baseline, candidates, load_policy(policy) if policy else project_policy()
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot compare candidates: {_input_error(exc)}", err=True)
        raise typer.Exit(2) from exc
    render = {
        LeaderboardFormat.terminal: format_leaderboard_terminal,
        LeaderboardFormat.markdown: format_leaderboard_markdown,
        LeaderboardFormat.json: format_json,
    }[format]
    _write_report(render(report), output, report.passed)


@app.command()
def stats(cassette_or_dir: Path) -> None:
    """Summarize tool usage, latency, token cost, and loops across cassettes."""
    try:
        usage = collect_stats(cassette_or_dir, project_policy())
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(f"Cannot summarize cassettes: {_input_error(exc)}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(format_stats(usage))


@app.command()
def proxy(
    command: list[str] | None = typer.Argument(
        None, help="Server command and arguments after --"
    ),
    url: str | None = typer.Option(
        None, "--url", help="Remote HTTP or HTTPS MCP endpoint."
    ),
    record: Path | None = typer.Option(None, "--record"),
    replay: Path | None = typer.Option(
        None,
        "--replay",
        help="Omit the upstream for offline replay of recorded MCP discovery and tool calls.",
    ),
) -> None:
    """Replay MCP offline or bridge stdio to a local or HTTP/SSE server."""
    if record is not None and replay is not None:
        raise typer.BadParameter("Choose only one of --record and --replay.")
    try:
        status = run_proxy(
            command or [], url=url, record_path=record, replay_path=replay
        )
    except MissingLifecycleError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo("Cannot run proxy. Check paths and input files.", err=True)
        raise typer.Exit(2) from exc
    raise typer.Exit(status)


@app.command()
def doctor(
    cassette_paths: list[Path] = typer.Argument(
        ..., help="One or more cassette files."
    ),
    quiet: bool = typer.Option(
        False, "--quiet", help="Only print warnings and errors."
    ),
) -> None:
    """Validate cassettes, summarize tool calls, and flag sensitive data."""
    try:
        patterns = project_policy().patterns
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(
            "Cannot validate evaltrace.yaml. Check policy fields and redaction patterns.",
            err=True,
        )
        raise typer.Exit(1) from exc

    failed = False
    for path in cassette_paths:
        prefix = (
            f"{Redactor(patterns).text(str(path))}: "
            if quiet or len(cassette_paths) > 1
            else ""
        )
        try:
            cassette = load_json(path)
        except ValidationError as exc:
            # Pydantic's default messages can include raw input and user-supplied keys.
            for error in exc.errors(
                include_input=False, include_context=False, include_url=False
            ):
                typer.echo(f"{prefix}Schema error: {error['type']}", err=True)
            failed = True
            continue
        except OSError as exc:
            typer.echo(f"{prefix}Cannot read cassette: {exc.strerror}", err=True)
            failed = True
            continue

        if not quiet:
            events = cassette.events
            typer.echo(f"{prefix}Events: {len(events)}")
            typer.echo(f"Unique tools: {len({event.tool_name for event in events})}")
            typer.echo(f"Total cost: ${cassette.metadata.total_cost_usd:.6f}")
            typer.echo(f"Total latency: {cassette.total_latency_ms:.2f} ms")

        clean = True
        for kind, location in scan(cassette.model_dump(mode="json"), patterns):
            clean = False
            if kind == "secret":
                failed = True
                typer.echo(f"{prefix}Potential unredacted secret at {location}")
            else:
                typer.echo(f"{prefix}Warning: potential PII ({kind}) at {location}")
        if clean and not quiet:
            typer.echo("No potential secrets or PII detected.")

    if failed:
        raise typer.Exit(1)


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_mtime_ns, info.st_size, info.st_ino


def _watch(baseline: Path, candidate: Path, policy: Path | None) -> None:
    paths = (baseline, candidate, policy or Path("evaltrace.yaml"))
    previous = None
    try:
        while True:
            current = tuple(_stamp(path) for path in paths)
            if current != previous:
                try:
                    report = diff_cassettes(
                        load_json(baseline),
                        load_json(candidate),
                        load_policy(policy) if policy else project_policy(),
                    )
                except (OSError, ValueError, yaml.YAMLError):
                    if previous is None:
                        typer.echo(
                            "Cannot start watch. Check cassette and policy files.",
                            err=True,
                        )
                        raise typer.Exit(2)
                    typer.echo("Waiting for valid cassettes and policy…", err=True)
                else:
                    if sys.stdout.isatty():
                        sys.stdout.write("\033[2J\033[H")
                    typer.echo(format_terminal(report))
                previous = current
            time.sleep(0.5)
    except KeyboardInterrupt:
        return
    except OSError as exc:
        typer.echo(f"Cannot watch files: {exc.strerror}", err=True)
        raise typer.Exit(2) from exc


@app.command("inspect")
def inspect_cassette(
    cassette_path: Path,
    full: bool = typer.Option(
        False, "--full", help="Expand masked argument and result previews."
    ),
) -> None:
    """Display the tool timeline with relative latency and loop markers."""
    try:
        policy = project_policy()
        cassette = load_json(cassette_path)
        color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
        typer.echo(
            format_inspect(cassette, policy, full=full, color=color), color=color
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        typer.echo(
            "Cannot inspect cassette. Check the file and evaltrace.yaml.", err=True
        )
        raise typer.Exit(2) from exc


@app.command()
def redact(
    cassette_path: Path,
    in_place: bool = typer.Option(
        False, "--in-place", help="Atomically replace the input cassette."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Write a scrubbed copy instead of stdout."
    ),
    policy: Path | None = typer.Option(
        None, "--policy", help="Defaults to evaltrace.yaml if present."
    ),
) -> None:
    """Mask credentials and personal data in an existing cassette."""
    if in_place and output is not None:
        raise typer.BadParameter("Choose only one of --in-place and --output.")
    try:
        if output is not None and output.exists() and output.samefile(cassette_path):
            raise typer.BadParameter("Use --in-place to replace the input cassette.")
        _check_output(output, policy or Path("evaltrace.yaml"))
        rules = load_policy(policy) if policy else project_policy()
        clean = sanitize(load_json(cassette_path), rules.patterns)
        content = clean.model_dump_json(indent=2)
        destination = cassette_path if in_place else output
        if destination is not None:
            _replace_file(destination, content + "\n")
        else:
            typer.echo(content)
    except OSError as exc:
        typer.echo(f"Cannot redact cassette: {exc.strerror}", err=True)
        raise typer.Exit(2) from exc
    except (ValueError, yaml.YAMLError) as exc:
        typer.echo(
            "Cannot redact cassette. Check the schema, policy, and conflicting redacted keys.",
            err=True,
        )
        raise typer.Exit(2) from exc


class ImportFormat(str, Enum):
    jsonl = "jsonl"
    otel = "otel"


class ExportFormat(str, Enum):
    otel = "otel"
    jsonl = "jsonl"
    mermaid = "mermaid"


@app.command("import")
def import_log(
    input_path: Path,
    output: Path = typer.Option(..., "--output"),
    format: ImportFormat = typer.Option(ImportFormat.jsonl, "--format"),
) -> None:
    """Convert a JSONL tool log or OTLP JSON trace to a cassette."""
    try:
        _check_output(output, input_path, Path("evaltrace.yaml"))
        cassette = (
            import_otel(input_path)
            if format == ImportFormat.otel
            else import_jsonl(input_path)
        )
        _replace_file(output, cassette.model_dump_json(indent=2) + "\n")
    except (OSError, JsonlError) as exc:
        typer.echo(
            f"Cannot import log: {_input_error(exc) if isinstance(exc, OSError) else exc}",
            err=True,
        )
        raise typer.Exit(2) from exc
    except (ValueError, yaml.YAMLError) as exc:
        typer.echo("Cannot import trace. Check the input and policy.", err=True)
        raise typer.Exit(2) from exc


@app.command("export")
def export_trace(
    cassette_path: Path,
    format: ExportFormat = typer.Option(..., "--format"),
    output: Path | None = typer.Option(None, "--output"),
) -> None:
    """Write OTLP JSON, JSONL or a Mermaid sequence diagram to stdout or a file."""
    try:
        _check_output(output, cassette_path, Path("evaltrace.yaml"))
        cassette = load_json(cassette_path)
        if format == ExportFormat.otel:
            content = (
                json.dumps(export_otel(cassette), indent=2, allow_nan=False) + "\n"
            )
        else:
            render = export_jsonl if format == ExportFormat.jsonl else export_mermaid
            content = render(sanitize(cassette, project_policy().patterns))
        if output is None:
            typer.echo(content, nl=False)
        else:
            _replace_file(output, content)
    except (ValueError, OSError, yaml.YAMLError) as exc:
        typer.echo(
            "Cannot export cassette. Check input and output paths and schema.", err=True
        )
        raise typer.Exit(2) from exc


@app.command()
def merge(
    paths: list[Path] = typer.Argument(...),
    output: Path = typer.Option(..., "--output"),
) -> None:
    """Combine two or more cassettes in command-line order."""
    if len(paths) < 2:
        raise typer.BadParameter("Provide at least two cassettes.")
    try:
        _check_output(output, *paths)
        merged = merge_cassettes([load_json(path) for path in paths])
        latency = merged.total_latency_ms
        _replace_file(output, merged.model_dump_json(indent=2) + "\n")
    except (ValueError, OSError, OverflowError) as exc:
        typer.echo("Cannot merge cassettes. Check paths, schemas and totals.", err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"Merged {len(merged.events)} calls · {merged.metadata.total_tokens} tokens · "
        f"${merged.metadata.total_cost_usd:.6f} · {latency:.2f} ms"
    )


@app.command()
def version() -> None:
    """Show the installed EvalTrace version."""
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    badge = typer.style("EVAL", fg="bright_cyan", bold=True) + typer.style(
        "TRACE", fg="bright_yellow", bold=True
    )
    typer.echo(f"{badge} {package_version('evaltrace')}", color=color)
