"""Plain text, HTML, and GitHub renderers for cassette comparisons."""

import json
from collections import Counter
from html import escape
from itertools import zip_longest
from math import isfinite

from .diff import JsonDiff, DiffReport, TimelineCall, normalized_events
from .policy import Policy
from .privacy import sanitize
from .schema import Cassette, ToolCallEvent
from .suite import Leaderboard, SuiteReport, UsageStats


def _percent(delta: float | None) -> str:
    return "from zero" if delta is None else f"{delta:+.2f}%"


def _change_rows(changes: list[JsonDiff]) -> list[str]:
    rows = []
    for diff in changes:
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
        position = f"#{diff.candidate_index + 1}"
        if diff.baseline_index != diff.candidate_index:
            position = f"#{diff.baseline_index + 1} -> {position}"
        rows.append(
            f"{diff.tool_name} {position} {diff.path or '<root>'}  {before} -> {after}"
        )
    return rows


def _sections(report: DiffReport) -> dict[str, list[str]]:
    return {
        "Failures": report.failures,
        "Added calls": [e.tool_name for e in report.added_calls],
        "Removed calls": [e.tool_name for e in report.removed_calls],
        "Reordered calls": [
            f"{e.tool_name}  #{e.baseline_index + 1} -> #{e.candidate_index + 1}"
            for e in report.reordered_calls
        ],
        "Argument diffs": _change_rows(report.arg_diffs),
        "Result diffs": _change_rows(report.result_diffs),
        "Error diffs": _change_rows(report.error_diffs),
        "Loops": [
            f"{loop.count}x {loop.tool_name} {json.dumps(loop.args, sort_keys=True)}"
            for loop in report.loops_detected
        ],
    }


def format_terminal(report: DiffReport) -> str:
    """Render the decision, metrics, and nonempty change groups."""
    report = report.for_display()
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
    report = report.for_display()
    lines = [
        "## Evaltrace — " + ("PASS" if report.passed else "FAIL"),
        "",
        "| Added | Removed | Reordered | Argument diffs | Result diffs | Error diffs | Loops | Cost | Latency |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| {len(report.added_calls)} | {len(report.removed_calls)} | {len(report.reordered_calls)} "
        f"| {len(report.arg_diffs)} | {len(report.result_diffs)} | {len(report.error_diffs)} | {len(report.loops_detected)} "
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


_STYLE = """
:root{color-scheme:dark;--line:#303948;--muted:#a8b6ca;--accent:#69e2ce;--bad:#ff9caa}
*{box-sizing:border-box}
body{margin:0;background:#0d1119;color:#edf2fa;font:15px/1.55 system-ui,sans-serif}
main{max-width:1040px;margin:auto;padding:4vw 4vw 64px}
header,table,details{background:#151c28;border:1px solid var(--line);border-radius:14px}
header{padding:clamp(16px,3vw,32px);background:linear-gradient(115deg,#1c2a3d,#151c28)}
h1,h2,p,dl,dd,ul{margin:0}
h1{display:flex;align-items:center;gap:14px;font-size:clamp(22px,4vw,32px);letter-spacing:-.04em}
h2{margin:30px 0 12px;font-size:19px}
.badge,small{display:inline-block;border-radius:6px;padding:3px 8px;font-size:12px;letter-spacing:.04em}
.badge{background:#143f39;color:var(--accent);border:1px solid currentColor}
p,dt,th,time{color:var(--muted)}
p{margin-top:10px}
dl,.pair{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
dl{border-top:1px solid var(--line);margin-top:22px;padding-top:18px}
dt,th,.pair b{font-size:12px;text-transform:uppercase;letter-spacing:.08em}
dd{font-size:clamp(16px,3vw,26px);font-weight:600;font-variant-numeric:tabular-nums}
table{width:100%;table-layout:fixed;border-spacing:0;overflow:hidden;text-align:left}
td,th,summary,.pair,li{padding:14px 18px;overflow-wrap:anywhere}
td{vertical-align:top;border-top:1px solid var(--line)}
td+td,th+th{border-left:1px solid var(--line)}
code,pre,time{font:14px/1.5 ui-monospace,monospace}
code{font-weight:bold}
i{font-style:normal;color:var(--accent);margin-right:10px}
time{display:block;margin-top:4px}
small{background:#27354b;color:#bad5ff;margin:6px 5px 0 0}
.failure{background:#3a202e;color:var(--bad);box-shadow:inset 3px 0 var(--bad)}
ul{padding:0;list-style:none}
li,details{margin-bottom:8px;border-radius:8px}
summary{cursor:pointer}
summary:hover,summary:focus-visible{color:var(--accent)}
.pair{grid-template-columns:repeat(2,minmax(0,1fr));border-top:1px solid var(--line)}
.pair b{color:var(--muted)}
pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0}
@media(max-width:540px){td,th,summary,.pair{padding:10px}.pair{grid-template-columns:1fr}}
"""


def _cell(call: TimelineCall | None, number: int) -> str:
    if call is None:
        return "<td>—</td>"
    style = ' class="failure"' if call.failed else ""
    labels = "".join(f"<small>{escape(label)}</small>" for label in call.labels)
    return (
        f"<td{style}><i>#{number}</i><code>{escape(call.tool_name)}</code>"
        f"<time>{call.latency_ms:,.2f} ms</time>{labels}</td>"
    )


def _change_html(diff: JsonDiff) -> str:
    def value(data: object, missing: bool) -> str:
        if missing:
            return "<em>Missing</em>"
        return escape(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), quote=False
        )

    return f"""<details>
<summary><code>{escape(diff.tool_name)}</code> · #{diff.baseline_index + 1} → #{diff.candidate_index + 1}
 · {escape(diff.path or "<root>")} <small>{diff.change}</small></summary>
<div class="pair">
<div><b>Baseline</b><pre>{value(diff.before, diff.change == "added")}</pre></div>
<div><b>Candidate</b><pre>{value(diff.after, diff.change == "removed")}</pre></div>
</div></details>"""


def format_html(report: DiffReport) -> str:
    """Render an offline report with native expandable argument and result changes."""
    report = report.for_display()
    status = "PASS" if report.passed else "FAIL"
    badge = "badge" if report.passed else "badge failure"
    failures = ""
    if report.failures:
        items = "".join(
            f'<li class="failure">{escape(reason)}</li>' for reason in report.failures
        )
        failures = f"<h2>Policy failures</h2><ul>{items}</ul>"
    old, new = report.baseline_timeline, report.candidate_timeline
    rows = "".join(
        f"<tr>{_cell(left, number)}{_cell(right, number)}</tr>"
        for number, (left, right) in enumerate(zip_longest(old, new), 1)
    )
    moves = ""
    if report.reordered_calls:
        items = "".join(
            f"<li><code>{escape(call.tool_name)}</code> · #{call.baseline_index + 1} → #{call.candidate_index + 1}</li>"
            for call in report.reordered_calls
        )
        moves = (
            f"<h2>Reordered calls · {len(report.reordered_calls)}</h2><ul>{items}</ul>"
        )
    arguments = "".join(map(_change_html, report.arg_diffs))
    results = "".join(map(_change_html, report.result_diffs))
    errors = "".join(map(_change_html, report.error_diffs))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EvalTrace · {status}</title><style>{_STYLE}</style></head>
<body><main>
<header><h1>EvalTrace <span class="{badge}">{status}</span></h1>
<p>{escape(report.summary)}</p>
<dl><div><dt>Cost delta</dt><dd>{_percent(report.cost_delta_pct)}</dd></div>
<div><dt>Latency delta</dt><dd>{_percent(report.latency_delta_pct)}</dd></div>
<div><dt>Loops</dt><dd>{len(report.loops_detected)}</dd></div></dl></header>
{failures}
<h2>Tool-call timeline</h2>
<table><thead><tr><th scope="col">Baseline · {len(old)}</th>
<th scope="col">Candidate · {len(new)}</th></tr></thead>
<tbody>{rows or '<tr><td colspan="2">No tool calls recorded.</td></tr>'}</tbody></table>
{moves}
<h2>Argument diffs · {len(report.arg_diffs)}</h2>
{arguments or "<p>No argument changes.</p>"}
<h2>Result diffs · {len(report.result_diffs)}</h2>
{results or "<p>No result changes.</p>"}
<h2>Error diffs · {len(report.error_diffs)}</h2>
{errors or "<p>No error changes.</p>"}
</main></body></html>"""


def format_json(report: DiffReport | SuiteReport | Leaderboard) -> str:
    return report.model_dump_json(indent=2)


def _suite_tables(report: SuiteReport) -> list[list[list[str]]]:
    report = report.for_display()
    s = report.summary
    cost = "N/A" if s.total == s.missing else _percent(s.cost_delta_pct)
    totals = [
        ["Total", "Passed", "Failed", "Missing", "Cost delta"],
        [str(s.total), str(s.passed), str(s.failed), str(s.missing), cost],
    ]
    cases = [["Cassette", "Status", "Details"]]
    for row in report.results:
        if row.report is None:
            detail = f"Missing {row.missing_side}"
        else:
            display = row.report.for_display()
            detail = " / ".join(display.failures) or display.summary
        cases.append([row.filename, row.status.upper(), detail])
    return [totals, cases]


def _terminal_table(table: list[list[str]]) -> str:
    widths = [max(map(len, column)) for column in zip(*table, strict=True)]
    lines = [
        "  ".join(
            cell.ljust(width) for cell, width in zip(row, widths, strict=True)
        ).rstrip()
        for row in table
    ]
    lines.insert(1, "  ".join("-" * width for width in widths))
    return "\n".join(lines)


def _markdown_table(table: list[list[str]], *, highlight_first: bool = False) -> str:
    lines = []
    for i, row in enumerate(table):
        cells = [
            escape(cell).replace("|", "&#124;").replace("\n", " ").replace("\r", " ")
            for cell in row
        ]
        if highlight_first and i == 1:
            cells[0] = f"**{cells[0]}**"
        lines.append("| " + " | ".join(cells) + " |")
    lines.insert(1, "|" + " --- |" * len(table[0]))
    return "\n".join(lines)


def format_suite_terminal(report: SuiteReport) -> str:
    title = "EvalTrace suite | " + ("PASS" if report.passed else "FAIL")
    return "\n\n".join([title, *map(_terminal_table, _suite_tables(report))])


def format_suite_markdown(report: SuiteReport) -> str:
    title = "## EvalTrace suite — " + ("PASS" if report.passed else "FAIL")
    return "\n\n".join([title, *map(_markdown_table, _suite_tables(report))])


def _leaderboard_table(report: Leaderboard) -> list[list[str]]:
    report = report.for_display()

    def label(text: str) -> str:
        return text if text.isprintable() else json.dumps(text)[1:-1]

    table = [
        [
            "Rank",
            "Candidate",
            "Model",
            "Status",
            "Cost (USD)",
            "Cost delta",
            "Latency (ms)",
            "Loops",
        ]
    ]
    for rank, row in enumerate(report.results, 1):
        table.append(
            [
                "1 BEST" if rank == 1 and row.passed else str(rank),
                label(row.candidate),
                label(row.model) or "—",
                "PASS" if row.passed else "FAIL",
                f"${row.total_cost_usd:.6f}",
                _percent(row.cost_delta_pct),
                f"{row.total_latency_ms:.2f}",
                str(row.loop_count),
            ]
        )
    return table


def format_leaderboard_terminal(report: Leaderboard) -> str:
    title = "EvalTrace leaderboard | " + ("PASS" if report.passed else "FAIL")
    return title + "\n\n" + _terminal_table(_leaderboard_table(report))


def format_leaderboard_markdown(report: Leaderboard) -> str:
    title = "## EvalTrace leaderboard — " + ("PASS" if report.passed else "FAIL")
    return (
        title
        + "\n\n"
        + _markdown_table(
            _leaderboard_table(report),
            highlight_first=report.best_candidate is not None,
        )
    )


def format_suite_html(report: SuiteReport) -> str:
    status = "PASS" if report.passed else "FAIL"
    tables = []
    for title, table in zip(("Summary", "Cassettes"), _suite_tables(report)):
        rows = []
        for i, row in enumerate(table):
            tag = "td" if i else "th"
            style = ' class="failure"' if row[1] in {"FAILED", "MISSING"} else ""
            cells = "".join(f"<{tag}>{escape(cell)}</{tag}>" for cell in row)
            rows.append(f"<tr{style}>{cells}</tr>")
        tables.append(f"<h2>{title}</h2><table>{''.join(rows)}</table>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>EvalTrace suite · {status}</title><style>{_STYLE}</style></head>
<body><main><h1>EvalTrace suite · {status}</h1>{"".join(tables)}</main></body></html>"""


def format_stats(stats: UsageStats) -> str:
    stats = stats.for_display()
    lines = [
        f"Cassettes: {stats.cassettes}",
        f"Tool calls: {stats.calls}",
        f"Average latency: {stats.average_latency_ms:.2f} ms",
        f"Total tokens: {stats.total_tokens}",
        f"Total cost: ${stats.total_cost_usd:.6f}",
        "",
        "Top tools",
    ]
    lines.extend([f"  {count}x {name}" for name, count in stats.tools] or ["  None"])
    lines.extend(["", "Loop hotspots"])
    lines.extend(
        [f"  {count}x {tool}  ({file})" for file, tool, count in stats.hotspots]
        or ["  None"]
    )
    return "\n".join(lines)


def _usage(event: ToolCallEvent) -> str:
    """Read explicit usage from JSON tool results without allocating run totals."""
    result = event.result if isinstance(event.result, dict) else {}
    usage = result.get("usage", result)
    if not isinstance(usage, dict):
        usage = {}
    tokens = usage.get("total_tokens")
    cost = usage.get("cost_usd", usage.get("total_cost_usd", result.get("cost_usd")))
    token_text = str(tokens) if type(tokens) is int and tokens >= 0 else "—"
    cost_text = (
        f"${cost:.6f}"
        if type(cost) in (int, float) and isfinite(cost) and cost >= 0
        else "—"
    )
    return f"{token_text} tokens · {cost_text}"


def format_inspect(
    cassette: Cassette, policy: Policy, *, full: bool = False, color: bool = False
) -> str:
    """Show calls in invocation order. Scale all bars against the longest call."""

    def paint(value: str, code: int) -> str:
        return f"\033[1;{code}m{value}\033[0m" if color else value

    def preview(value: object) -> str:
        text = json.dumps(
            value, ensure_ascii=False, sort_keys=True, indent=2 if full else None
        )
        if full:
            return text.replace("\n", "\n            ")
        return text if len(text) <= 68 else text[:67] + "…"

    events = sanitize(cassette, policy.patterns).events
    keys = [
        (event.tool_name, json.dumps(event.args, sort_keys=True))
        for event in normalized_events(cassette, policy)
    ]
    counts = Counter(keys)
    slowest = max((event.latency_ms for event in events), default=0)
    meta = cassette.metadata
    lines = [
        paint("EvalTrace · Tool timeline", 96),
        f"{len(events)} calls · {meta.total_tokens} tokens · ${meta.total_cost_usd:.6f} total",
        f"Longest call: {slowest:.2f} ms · — = usage unavailable",
    ]
    for i, (event, key) in enumerate(zip(events, keys, strict=True), 1):
        width = (
            max(1, round(event.latency_ms / slowest * 20)) if event.latency_ms else 0
        )
        bar = paint("█" * width, 91 if event.error is not None else 96) + "░" * (
            20 - width
        )
        name = json.dumps(event.tool_name, ensure_ascii=False)[1:-1]
        label = f"#{i:02d}  {paint(name, 96)}"
        if counts[key] > policy.max_loops:
            label += paint(f"  LOOP ×{counts[key]}", 93)
        if event.error is not None:
            label += paint("  ERROR", 91)
        lines.extend(
            [
                "",
                label,
                f"     {bar}  {event.latency_ms:.2f} ms · {_usage(event)}",
                f"     args   {preview(event.args)}",
                f"     error  {preview(event.error)}"
                if event.error is not None
                else f"     result {preview(event.result)}",
            ]
        )
    return "\n".join(lines)
