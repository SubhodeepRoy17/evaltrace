"""Responsive terminal layout. Rows use display columns, including wide glyphs."""

from typing import TYPE_CHECKING

from prompt_toolkit.utils import get_cwidth

from . import __version__

if TYPE_CHECKING:
    from .workspace import Workspace

Row = list[tuple[str, str]]


def printable(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text)


def theme(mono: bool) -> dict[str, str]:
    if mono:
        return {
            "selected": "reverse",
            "title": "bold",
            "mint": "bold",
            "input": "underline",
        }
    return {
        "": "bg:#101821 #d7e3ee",
        "title": "bold #f1f6fc",
        "mint": "bold #53e6bd",
        "coral": "bold #ff936f",
        "muted": "#91a8bf",
        "line": "#385065",
        "blue": "#8ac9ff",
        "panel": "bg:#172535 #91a8bf",
        "input": "bg:#203248 #f2f7ff",
        "selected": "bg:#1b4145 bold noreverse #bcffed",
        "badge": "bg:#53e6bd #0b2227 bold",
        "bad": "bg:#ff936f #261b19 bold",
    }


def clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    end = 0
    space = width - 1
    for c in text:
        space -= get_cwidth(c)
        if space < 0:
            break
        end += 1
    return text[:end] + "…"


def pad(text: str, width: int) -> str:
    text = clip(text, width)
    return text + " " * max(0, width - get_cwidth(text))


def span(style: str, text: str) -> tuple[str, str]:
    return " ".join("class:" + name for name in style.split()), text


def screen(ui: "Workspace", columns: int, height: int) -> Row:
    from .workspace import COMMANDS
    from .workspace_diff import FILTERS, wrap

    width = max(10, min(112, columns - 4))
    left = " " * max(0, (columns - width) // 2)
    rows: list[Row] = []

    def row(*parts: tuple[str, str]) -> None:
        rows.append([span("line", left), *parts])

    def rule() -> None:
        row(span("line", "─" * width))

    if columns < 36 or height < 8:
        return [
            span("title", "EvalTrace"),
            ("", "\nResize to 36 × 10 or larger.\nCtrl+D to exit."),
        ]
    if height >= 22:
        row()
    if ui.brand:
        brand = "▂▅█▃▁▆▂  EVALTRACE" if width >= 44 else "EVALTRACE"
        suffix = f"v{__version__}"
        row(
            span("mint", brand),
            span("muted", "   /   "),
            span("title", pad(ui.project, width - len(brand) - 7 - len(suffix))),
            span("blue", suffix),
        )
    if ui.notice:
        for notice_line in (
            ui.notice.split("  ·  ") if len(ui.notice) > width else [ui.notice]
        ):
            row(span("coral", clip(notice_line, width)))
    rule()
    options = ui.suggestions
    if ui.confirming and ui.comparison:
        row(span("bad", " REPLACE BASELINE?  [y/N] "))
        for label, file in (
            ("From", ui.comparison.candidate),
            ("To", ui.comparison.baseline),
        ):
            for part in wrap(f"{label}   {file.label}", width):
                row(span("title", part))
    elif options:
        row(
            span("mint", "COMMANDS"),
            span("muted", "   Type to filter   ·   Tab to complete"),
        )
        limit = max(1, height - len(rows) - 1)
        start = max(0, ui.index - limit + 1)
        for i in range(start, min(len(options), start + limit)):
            cmd = options[i]
            label = (" ▸ " if i == ui.index else "   ") + f"/{cmd:<16}  {COMMANDS[cmd]}"
            row(span("selected" if i == ui.index else "blue", pad(label, width)))
    elif ui.action == "script" and not ui.baseline:
        row(span("coral", "01 / 02    "), span("title", "RECORD   ·   Python script"))
        row()
        row(span("blue", "  Enter a script path and optional arguments."))
        row(span("muted", "  Example   agent.py A12"))
        row()
        row(
            span(
                "title",
                "  This runs live code. Use a trusted script with @trace tools.",
            )
        )
    elif ui.action == "save":
        row(span("coral", "02 / 02    "), span("title", "RECORD   ·   Destination"))
        row()
        row(span("blue", "  Edit the path below or press Enter to use the default."))
        row(span("muted", "  Existing files are protected here."))
    elif ui.action == "script" and ui.baseline:
        row(
            span("mint", "REPLAY"),
            span("title", "   " + clip(ui.baseline.label, width - 10)),
        )
        row()
        row(span("blue", "  Script path   →   agent.py"))
        row(span("muted", "  Only traced tools replay offline. Other code runs live."))
    elif ui.task or ui.report:
        badge = (
            " RUNNING "
            if ui.task
            else (" HELP " if ui.status is None else f" EXIT {ui.status} ")
        )
        row(
            span("bad" if ui.status else "badge", badge),
            span("title", "   " + clip(ui.title, width - len(badge) - 3)),
        )
        if ui.comparison:
            tabs = [
                span(
                    "selected" if ui.filter_key == key else "muted", f" {key} {label} "
                )
                for key, label in FILTERS.items()
            ]
            if width < 48:
                row(*tabs[:3])
                row(*tabs[3:])
            else:
                row(*tabs)
        else:
            rule()
        limit = max(1, height - len(rows) - 1)
        lines = [] if ui.task else ui.lines(width)
        ui.scroll = min(ui.scroll, max(0, len(lines) - limit))
        for line in lines[ui.scroll : ui.scroll + limit]:
            style = (
                "coral"
                if "FAIL" in line or "ERROR" in line or line.startswith("! ")
                else "mint"
                if "PASS" in line or "█" in line
                else "blue"
                if line.startswith(
                    (
                        "/",
                        "#",
                        "◆ ",
                        "  Argument diffs",
                        "  Result diffs",
                        "  Error diffs",
                    )
                )
                else "title"
                if line.endswith("diffs")
                else ""
            )
            row(span(style, clip(line, width)))
        if len(lines) > limit:
            row(
                span(
                    "muted",
                    f"  {ui.scroll + 1}–{ui.scroll + limit} of {len(lines)}    PgUp / PgDn",
                )
            )
    else:
        items = ui.matches
        count = len(ui.entries)
        policy = ui.policy
        label = "CASSETTES" if not ui.action else f"SELECT  /{ui.action}"
        if ui.action == "diff":
            label = (
                "01   SELECT BASELINE" if not ui.baseline else "02   SELECT CANDIDATE"
            )
        row(
            span("title", label),
            span("mint", pad(f"   {len(items)}", width - len(label) - len(policy) - 2)),
            span("coral" if "Invalid" in policy else "muted", "● " + policy),
        )
        if count and height >= 19 and width >= 55 and not ui.action:
            valid = [entry for entry in ui.entries if entry.count >= 0]
            metrics = [
                ("CALLS", f"{sum(e.count for e in valid):,}"),
                ("TOOL TIME", f"{sum(e.latency for e in valid):,.1f} ms"),
                ("COST", f"${sum(e.cost for e in valid):,.4f}"),
                ("ERRORS", str(sum(e.errors for e in valid))),
            ]
            row()
            cell = (width - 6) // 4
            for j in range(2):
                parts = []
                for i, metric in enumerate(metrics):
                    if i:
                        parts.append(span("line", "  "))
                    ink = (
                        "panel"
                        if not j
                        else (
                            "panel coral"
                            if i == 3 and metric[1] != "0"
                            else "panel title"
                        )
                    )
                    parts.append(span(ink, pad("  " + metric[j], cell)))
                row(*parts)
        if ui.baseline:
            row(span("blue", clip("Baseline   " + ui.baseline.label, width)))
        if not items:
            row()
            if count:
                row(
                    span("muted", "No matching recordings. Clear your search with Esc.")
                )
            elif policy == "Invalid policy":
                row(span("coral", "Check evaltrace.yaml and run /refresh."))
            elif policy != "Scanning…":
                row(span("title", "Record your first run"))
                row(
                    span(
                        "muted",
                        "Trace a Python tool with @trace, then run your script here.",
                    )
                )
                row()
                for name, line in [
                    ("01", "/init --project"),
                    ("02", "/record cassettes/base.json agent.py"),
                    ("03", "/inspect"),
                ]:
                    row(span("mint", f"   {name}   "), span("blue", line))
                row()
                row(span("muted", "Auto-discovery   cassettes/  +  tests/cassettes/"))
        else:
            current = items[min(ui.index, len(items) - 1)]
            detail = width >= 86
            table = width - 37 if detail else width
            money = table >= 54
            name_width = max(5, table - (35 if money else 23))

            def table_row(name: str, calls: str, ms: str, cost: str) -> str:
                return (
                    pad(name, name_width)
                    + f"{calls:>8}  {ms:>11}"
                    + (f"  {cost:>10}" if money else "")
                )

            if height >= 17:
                row()
            row(
                span(
                    "muted",
                    pad(table_row("   FILE", "CALLS", "TOTAL MS", "COST USD"), table),
                ),
                span("line", "  │  ") if detail else ("", ""),
                span("blue", "LATENCY ms  /  " + clip(current.label, 17))
                if detail
                else ("", ""),
            )
            limit = max(1, height - len(rows) - 4)
            start = max(0, ui.index - limit + 1)
            peak = max((p[1] for p in current.preview), default=0)
            for offset in range(
                min(
                    limit,
                    max(len(items) - start, len(current.preview) if detail else 0),
                )
            ):
                i = start + offset
                line, style = "", ""
                if i < len(items):
                    entry = items[i]
                    name = (" ▸ " if i == ui.index else "   ") + entry.label
                    line = (
                        table_row(
                            name,
                            str(entry.count),
                            f"{entry.latency:,.1f}",
                            f"{entry.cost:.5f}",
                        )
                        if entry.count >= 0
                        else pad(name, name_width) + " INVALID"
                    )
                    style = (
                        "selected"
                        if i == ui.index
                        else ("coral" if entry.count < 0 else "")
                    )
                parts = [span(style, pad(line, table))]
                if detail:
                    parts.append(span("line", "  │  "))
                    if offset < len(current.preview):
                        tool, ms, failed = current.preview[offset]
                        bar = round(ms / peak * 8) if peak else 0
                        parts.extend(
                            [
                                span(
                                    "coral" if failed else "mint",
                                    "█" * bar + "·" * (8 - bar),
                                ),
                                span("muted", f" {ms:6.1f}  "),
                                span("title", clip(tool, 15)),
                            ]
                        )
                row(*parts)
            if height >= 15 and len(rows) + 4 <= height:
                row()
                if current.count < 0:
                    row(span("coral", "Invalid cassette   ·   F4 for diagnostics"))
                else:
                    spark = "".join(
                        "▁▂▃▄▅▆▇█"[round(ms * 7 / peak) if peak else 0]
                        for _, ms, _ in current.preview
                    )
                    row(
                        span("mint", spark + "   " if spark and width > 48 else ""),
                        span(
                            "blue",
                            clip(current.label, width - (32 if width > 48 else 20)),
                        ),
                        span(
                            "coral" if current.errors else "mint",
                            f"   ·   {current.errors} error"
                            + ("s" if current.errors != 1 else ""),
                        ),
                    )
        while len(rows) < height - 2:
            row()
        rule()
        row(
            span("mint", "F2 "),
            span("title", "Record     "),
            span("mint", "F3 "),
            span("title", "Compare     "),
            span("mint", "F4 "),
            span("title", "Doctor     "),
            span(
                "muted", "/ Commands   ·   Type to filter" if width >= 74 else "/ Menu"
            ),
        )
    output: Row = []
    for i, line in enumerate(rows[: max(1, height)]):
        if i:
            output.append(("", "\n"))
        output.extend(line)
    return output
