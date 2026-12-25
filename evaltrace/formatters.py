"""Plain text and GitHub renderers for cassette comparisons."""

import json

from .diff import DiffReport


def _percent(delta: float | None) -> str:
    return "from zero" if delta is None else f"{delta:+.2f}%"


def _sections(report: DiffReport) -> dict[str, list[str]]:
    arguments = []
    for diff in report.arg_diffs:
        before = (
            "<missing>"
            if diff.change == "added"
            else json.dumps(diff.before, sort_keys=True)
        )
        after = (
            "<missing>"
            if diff.change == "removed"
            else json.dumps(diff.after, sort_keys=True)
        )
        arguments.append(
            f"{diff.tool_name} #{diff.candidate_index + 1} {diff.path}  {before} -> {after}"
        )
    return {
        "Failures": report.failures,
        "Added calls": [e.tool_name for e in report.added_calls],
        "Removed calls": [e.tool_name for e in report.removed_calls],
        "Reordered calls": [
            f"{e.tool_name}  #{e.baseline_index + 1} -> #{e.candidate_index + 1}"
            for e in report.reordered_calls
        ],
        "Argument diffs": arguments,
        "Loops": [
            f"{loop.count}x {loop.tool_name} {json.dumps(loop.args, sort_keys=True)}"
            for loop in report.loops_detected
        ],
    }


def format_terminal(report: DiffReport) -> str:
    """Render the decision, metrics, and nonempty change groups."""
    lines = [
        f"Evaltrace | {'PASS' if report.passed else 'FAIL'}",
        report.summary,
        f"Cost {_percent(report.cost_delta_pct)}  |  Latency {_percent(report.latency_delta_pct)}",
    ]
    for title, rows in _sections(report).items():
        if rows:
            lines.extend(["", title])
            lines.extend(f"  - {row}" for row in rows)
    return "\n".join(lines)


def format_github_markdown(report: DiffReport) -> str:
    """Keep the decision visible and bound the size of each comment section."""
    lines = [
        "## Evaltrace — " + ("PASS" if report.passed else "FAIL"),
        "",
        "| Added | Removed | Reordered | Argument diffs | Loops | Cost | Latency |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| {len(report.added_calls)} | {len(report.removed_calls)} | {len(report.reordered_calls)} "
        f"| {len(report.arg_diffs)} | {len(report.loops_detected)} "
        f"| {_percent(report.cost_delta_pct)} | {_percent(report.latency_delta_pct)} |",
    ]
    for title, rows in _sections(report).items():
        if not rows:
            continue
        collapse = title != "Failures"
        lines.append("")
        if collapse:
            lines.extend([f"<details><summary>{title} ({len(rows)})</summary>", ""])
        else:
            lines.extend(["**Failures**", ""])
        # Keep cassette text inside the fence, including embedded Markdown.
        body = "\n".join(rows).replace("`", "\\u0060")
        if len(body) > 8000:
            body = body[:8000] + "\n… truncated"
        lines.extend(["```text", body, "```"])
        if collapse:
            lines.extend(["", "</details>"])
    return "\n".join(lines)
