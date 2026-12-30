"""Interactive cassette browser. Commands run through the installed CLI, without a shell."""

import asyncio
import os
import shlex
import sys
import textwrap
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from threading import Thread

import typer
import yaml
from packaging.version import Version
from prompt_toolkit import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.processors import BeforeInput
from prompt_toolkit.styles import Style

from . import __version__, updates
from .policy import project_policy
from .privacy import Redactor
from .schema import load_json
from .workspace_diff import Comparison, FILTERS, render_diff, terminal_pair
from .workspace_view import printable, screen, theme

COMMANDS = {
    "inspect": "Explore the tool timeline",
    "diff": "Pick a baseline and a candidate",
    "doctor": "Check schema, secrets and personal data",
    "stats": "Summarize usage and loops",
    "benchmark": "Rank the other recordings against one baseline",
    "record": "Record a Python script",
    "replay": "Replay a Python script",
    "init": "Create evaltrace.yaml   ·   --project for CI",
    "run": "Compare suites   ·   BASE_DIR NEXT_DIR",
    "compare-many": "Rank runs   ·   BASE CANDIDATE …",
    "redact": "Scrub a cassette   ·   FILE --output COPY",
    "merge": "Combine traces   ·   FILE FILE --output FILE",
    "import": "Convert JSONL or OTLP JSON   ·   LOG --output FILE",
    "export": "Convert a trace   ·   FILE --format mermaid|jsonl|otel",
    "refresh": "Rescan the workspace",
    "update": "Check PyPI for a newer version",
    "version": "Show the installed version",
    "clear": "Return to the cassette browser",
    "help": "Show commands and keyboard shortcuts",
    "exit": "Close the workspace",
}


@dataclass(frozen=True)
class Entry:
    path: Path
    label: str
    count: int
    cost: float = 0
    latency: float = 0
    errors: int = 0
    preview: tuple[tuple[str, float, bool], ...] = ()


def discover() -> tuple[str, str, list[Entry]]:
    """Keep summaries only. Never render arbitrary raw arguments or errors."""
    try:
        safe = Redactor(project_policy().patterns)
    except (OSError, ValueError, yaml.YAMLError):
        return "Workspace", "Invalid policy", []
    policy = "evaltrace.yaml" if Path("evaltrace.yaml").is_file() else "Default policy"
    entries = []
    for root in (Path("cassettes"), Path("tests/cassettes")):
        for path in sorted(root.rglob("*.json")):
            if not path.is_file():
                continue
            label = printable(
                safe.text(
                    path.relative_to("cassettes").as_posix()
                    if root == Path("cassettes")
                    else path.as_posix()
                )
            )
            try:
                cassette = load_json(path)
                preview = tuple(
                    (
                        printable(safe.text(e.tool_name)),
                        e.latency_ms,
                        e.error is not None,
                    )
                    for e in cassette.events[:10]
                )
                entries.append(
                    Entry(
                        path,
                        label,
                        len(cassette.events),
                        cassette.metadata.total_cost_usd,
                        cassette.total_latency_ms,
                        sum(e.error is not None for e in cassette.events),
                        preview,
                    )
                )
            except (ValueError, OSError, RecursionError):
                entries.append(Entry(path, label, -1))
    return printable(safe.text(Path.cwd().name)), policy, entries


@cache
def flags(command: str) -> tuple[str, ...]:
    from typer.main import get_command
    from .cli import app

    if command == "benchmark":
        command = "compare-many"
    subcommand = get_command(app).commands.get(command)
    if not subcommand:
        return ()
    return (
        "--help",
        *(
            option
            for param in subcommand.params
            for option in param.opts
            if option.startswith("--") and option != "--watch"
        ),
    )


def arguments(line: str) -> list[str]:
    lexer = shlex.shlex(line.lstrip("/"), posix=True)
    lexer.whitespace_split = True
    lexer.commenters = lexer.escape = ""
    return list(lexer)


class Workspace:
    def __init__(self, show_brand: bool = True) -> None:
        self.brand = show_brand
        self.project = "Workspace"
        self.policy = "Scanning…"
        self.entries: list[Entry] = []
        self.action = ""
        self.script: list[str] = []
        self.baseline: Entry | None = None
        self.index = self.scroll = 0
        self.history: list[str] = []
        self.history_index = 0
        self.notice = self.hint = ""
        self.comparison: Comparison | None = None
        self.filter_key = "1"
        self.confirming = False
        self.report: list[str] = []
        self._wrapped: list[str] = []
        self._width = 0
        self.title = ""
        self.status: int | None = None
        self.task: asyncio.Task | None = None
        self.checking = False
        self.buffer = Buffer(multiline=False, on_text_changed=self._edited)
        self.keys = KeyBindings()
        self._bindings()

    @property
    def text(self) -> str:
        return self.buffer.text

    @property
    def matches(self) -> list[Entry]:
        term = "" if self.text.startswith("/") else self.text.casefold()
        return [
            e for e in self.entries if e != self.baseline and term in e.label.casefold()
        ]

    @property
    def suggestions(self) -> list[str]:
        if (
            self.text.startswith("/")
            and " " not in self.text
            and self.action not in {"script", "save"}
        ):
            return [cmd for cmd in COMMANDS if cmd.startswith(self.text[1:])]
        return []

    def lines(self, width: int) -> list[str]:
        if self._width != width:
            if self.comparison:
                self._wrapped = render_diff(self.comparison, width, self.filter_key)
                self._width = width
                return self._wrapped
            wrap = textwrap.TextWrapper(
                width=width, subsequent_indent="  ", break_on_hyphens=False
            )
            self._wrapped = [
                part for line in self.report for part in (wrap.wrap(line) or [""])
            ]
            self._width = width
        return self._wrapped

    def _edited(self, _: Buffer) -> None:
        self.index = self.scroll = 0
        self.hint = ""

    def fill(self, value: str = "") -> None:
        self.buffer.document = Document(value, len(value))

    def home(self) -> None:
        self.action = self.title = self.hint = ""
        self.script = []
        self.baseline = self.status = None
        self.comparison = None
        self.confirming = False
        self.filter_key = "1"
        self.report = []
        self._wrapped = []
        self._width = 0
        self.index = self.scroll = 0
        self.history_index = len(self.history)
        self.fill()

    async def scan(self) -> None:
        try:
            self.project, self.policy, self.entries = await asyncio.to_thread(discover)
        except OSError:
            self.hint = "Cannot read the workspace."
        self.index = 0
        self.app.invalidate()

    def check(self, manual: bool) -> None:
        if updates.disabled():
            if manual:
                self.hint = "Update checks are disabled."
            return
        if self.checking:
            if manual:
                self.hint = "Update check in progress…"
            return
        self.checking = True
        if manual:
            self.hint = "Checking PyPI…"
        loop = asyncio.get_running_loop()

        def finish(version: Version | None) -> None:
            self.checking = False
            if version:
                self.notice = ""
            if version and version > Version(__version__):
                self.notice = f"↑ {version} available  ·  python -m pip install --upgrade evaltrace"
            if manual or self.hint == "Update check in progress…":
                self.hint = (
                    ""
                    if self.notice
                    else ("Up to date." if version else "PyPI unavailable.")
                )
            self.app.invalidate()

        def worker() -> None:
            try:
                version = updates.latest(refresh=manual)
            except Exception:
                version = None  # Update notices must never interrupt a session.
            try:
                loop.call_soon_threadsafe(finish, version)
            except RuntimeError:
                pass  # The user already closed the workspace.

        Thread(target=worker, daemon=True).start()

    def choose(self, command: str) -> None:
        self.home()
        if command in ("diff", "benchmark") and len(self.entries) < 2:
            self.hint = (
                "Two recordings needed. Use /record or enter paths after the command."
            )
        elif not self.entries:
            self.hint = "No recordings found. Use /record or enter a file path."
        else:
            self.action = command

    def select(self) -> None:
        items = self.matches
        if not items:
            self.hint = "No match. Clear the filter or use /help."
            return
        item = items[min(self.index, len(items) - 1)]
        path = str(item.path)
        if self.action == "diff" and not self.baseline:
            self.baseline = item
            self.index = 0
            self.fill()
        elif self.action == "diff":
            self.execute(["diff", str(self.baseline.path), path])
        elif self.action == "benchmark":
            self.execute(
                [
                    "compare-many",
                    path,
                    *(str(e.path) for e in self.entries if e != item),
                ]
            )
        elif self.action == "replay":
            self.home()
            self.action = "script"
            self.baseline = item
            self.hint = "Enter a Python script path and optional arguments."
        else:
            self.execute([self.action or "inspect", path])

    def dispatch(self, line: str) -> None:
        try:
            args = arguments(line)
        except ValueError:
            self.hint = "Close the quoted path first."
            return
        if not args or args[0] not in COMMANDS:
            self.hint = "Unknown command. Try /help."
            return
        name = args[0]
        if not self.history or self.history[-1] != line:
            self.history = [*self.history[-99:], line]
        self.home()
        if name == "exit":
            self.app.exit()
        elif name == "refresh":
            self.app.create_background_task(self.scan())
        elif name == "update":
            self.check(True)
        elif name == "clear":
            return
        elif name == "help":
            self.title = "Command reference"
            self.report = [
                "Enter a slash command or use its CLI arguments. Quote paths with spaces.",
                "Use /diff --help for flags. Run proxy and diff --watch in a separate terminal.",
                "Ctrl+P / Ctrl+N   history    ·    Ctrl+C   cancel    ·    Ctrl+D   exit",
                "",
                *(f"/{cmd:<15}  {help_text}" for cmd, help_text in COMMANDS.items()),
            ]
        elif name == "record" and len(args) == 1:
            self.action = "script"
        elif len(args) == 1 and name in {
            "inspect",
            "diff",
            "doctor",
            "stats",
            "benchmark",
            "replay",
        }:
            self.choose(name)
        elif "--watch" in args and name == "diff":
            self.hint = "Run evaltrace diff --watch in a separate terminal."
        else:
            if name == "benchmark":
                args[0] = "compare-many"
            self.execute(args)

    def execute(self, args: list[str]) -> None:
        self.home()
        self.title = "/" + args[0]
        if args[0] in {"inspect", "doctor", "stats", "diff", "record", "replay"}:
            selected = {str(e.path): e.label for e in self.entries}
            labels = [selected[a] for a in args[1:3] if a in selected]
            if labels:
                self.title += "    " + "  →  ".join(labels)
        self.task = self.app.create_background_task(self._run(args))
        self.task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        # Cancellation can win the race before the coroutine starts.
        if self.task is task:
            self.task = None
            if task.cancelled():
                self.home()
            self.app.invalidate()

    async def _run(self, args: list[str]) -> None:
        proc = None
        try:
            pair = terminal_pair(args[1:]) if args[0] == "diff" else None
            if pair:
                try:
                    view = await asyncio.to_thread(Comparison.read, *pair)
                except (OSError, ValueError, RecursionError, yaml.YAMLError):
                    self.status = 2
                    self.report = [
                        "Cannot compare cassettes. Check paths and input files."
                    ]
                    return
                self.comparison = view
                self.status = int(not view.report.passed)
                self.title = f"{view.baseline.label}  →  {view.candidate.label}"
                self.report = [view.report.summary]
                return
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-P",
                "-X",
                "utf8",
                "-c",
                "from evaltrace.cli import app; app()",
                "--no-banner",
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "NO_COLOR": "1", "TERM": "dumb"},
            )
            output, _ = await proc.communicate()
            self.status = proc.returncode
            content = output.decode("utf-8", "replace")
            if args[0] in {"record", "replay"}:
                try:
                    content = Redactor(project_policy().patterns).text(content)
                except (OSError, ValueError, RecursionError, yaml.YAMLError):
                    content = "Script output hidden. Check the policy and recording."
            self.report = [printable(line) for line in content.splitlines()] or [
                "Done."
            ]
            if (
                args[0] in {"record", "init", "merge", "import", "redact"}
                or "--output" in args
            ):
                await self.scan()
        except asyncio.CancelledError:
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
            self.home()
            self.hint = "Command cancelled."
        except (OSError, ValueError):
            self.status, self.report = 2, ["Could not start the command."]

    def confirm_promotion(self, accept: bool) -> None:
        if not self.confirming or not self.comparison:
            return
        self.confirming = False
        if not accept:
            self.hint = "Cancelled. Baseline unchanged."
            return
        try:
            self.comparison.promote()
        except (OSError, ValueError, typer.BadParameter):
            self.hint = "Not promoted. Check files and compare again."
            return
        self.home()
        self.hint = "Promoted candidate to baseline."
        self.app.create_background_task(self.scan())

    def _bindings(self) -> None:
        bind = self.keys.add

        reviewing = Condition(
            lambda: (
                self.comparison is not None
                and not self.text
                and not self.task
                and not self.confirming
            )
        )
        confirming = Condition(lambda: self.confirming)

        @bind("a", filter=reviewing)
        def promote(event: KeyPressEvent) -> None:
            self.confirming = True
            self.hint = ""

        @bind("<any>", filter=confirming, eager=True)
        def answer(event: KeyPressEvent) -> None:
            self.confirm_promotion(event.data in {"y", "Y"})

        def filter_calls(event: KeyPressEvent) -> None:
            key = event.data
            self.filter_key = "1" if self.filter_key == key else key
            self._width = self.scroll = 0
            self.hint = ""

        for key in FILTERS:
            bind(key, filter=reviewing)(filter_calls)

        @bind("enter")
        def accept(event: KeyPressEvent) -> None:
            if self.task:
                return
            if self.action == "save":
                if not self.text.strip() or Path(self.text).suffix.lower() != ".json":
                    self.hint = "Choose a JSON filename."
                elif Path(self.text).exists():
                    self.hint = "File exists. Choose a new name or use /record FILE SCRIPT to replace it."
                else:
                    self.execute(["record", self.text, *self.script])
            elif self.action == "script":
                try:
                    args = arguments("script " + self.text)[1:]
                except ValueError:
                    self.hint = "Close the quoted path first."
                    return
                if not args or not Path(args[0]).is_file():
                    self.hint = "Enter an existing Python script."
                    return
                script, *params = args
                self.script = [script, "--", *params]
                if self.baseline:
                    self.execute(["replay", str(self.baseline.path), *self.script])
                else:
                    self.action = "save"
                    self.fill("cassettes/run.json")
            elif self.text.startswith("/"):
                options = self.suggestions
                if options and (self.text[1:] not in options or self.index):
                    self.dispatch("/" + options[self.index])
                else:
                    self.dispatch(self.text)
            elif not self.report:
                self.select()

        @bind("tab")
        def complete(event: KeyPressEvent) -> None:
            if self.action == "save":
                return
            if self.suggestions:
                self.fill("/" + self.suggestions[self.index])
            elif self.text.startswith("/") or self.action == "script":
                _, _, prefix = self.text.rpartition(" ")
                stem = self.text[: len(self.text) - len(prefix)]
                if prefix.startswith("-") and self.action not in {"script", "save"}:
                    command = self.text[1:].split()[0]
                    options = [f for f in flags(command) if f.startswith(prefix)]
                else:
                    files = (
                        []
                        if self.action == "script"
                        else [e.path for e in self.entries]
                    )
                    files.extend(Path(".").glob("*.py"))
                    try:
                        safe = Redactor(project_policy().patterns)
                        options = [
                            str(p)
                            for p in files
                            if str(p).startswith(prefix)
                            and printable(safe.text(str(p))) == str(p)
                        ]
                    except (OSError, ValueError, yaml.YAMLError):
                        options = []
                if options:
                    value = os.path.commonprefix(options)
                    if len(options) == 1 and " " in value:
                        value = f'"{value}"'
                    self.fill(stem + value)
                    self.hint = (
                        printable("   ".join(options[:3])) if len(options) > 1 else ""
                    )
            else:
                self.fill("/")

        @bind("up")
        @bind("down")
        @bind("pageup")
        @bind("pagedown")
        def move(event: KeyPressEvent) -> None:
            delta = -1 if event.key_sequence[0].key in ("up", "pageup") else 1
            if event.key_sequence[0].key in ("pageup", "pagedown"):
                delta *= max(1, self.app.output.get_size().rows - 12)
            if self.report and not self.suggestions:
                self.scroll = max(0, self.scroll + delta)
            else:
                count = len(self.suggestions) or len(self.matches)
                self.index = max(0, min(self.index + delta, count - 1))

        @bind("c-p")
        @bind("c-n")
        def history(event: KeyPressEvent) -> None:
            delta = -1 if event.key_sequence[0].key == "c-p" else 1
            self.history_index = max(
                0, min(len(self.history), self.history_index + delta)
            )
            self.fill(
                self.history[self.history_index]
                if self.history_index < len(self.history)
                else ""
            )

        @bind("escape", eager=True, filter=~confirming)
        @bind("c-c")
        def back(event: KeyPressEvent) -> None:
            if self.task:
                self.task.cancel()
            else:
                self.home()

        @bind("c-d")
        def quit_session(event: KeyPressEvent) -> None:
            self.app.exit()

        @bind("f1")
        @bind("f2")
        @bind("f3")
        @bind("f4")
        def shortcut(event: KeyPressEvent) -> None:
            if not self.task:
                self.dispatch(
                    {"f1": "/help", "f2": "/record", "f3": "/diff", "f4": "/doctor"}[
                        event.key_sequence[0].key
                    ]
                )

    def run(self) -> None:
        def draw() -> list[tuple[str, str]]:
            size = self.app.output.get_size()
            return screen(self, size.columns, size.rows - 2)

        def footer() -> list[tuple[str, str]]:
            width = self.app.output.get_size().columns
            if self.confirming:
                return [("class:coral", "  Replace baseline? [y/N]")]
            if self.hint:
                return [("class:blue", "  " + self.hint)]
            if self.task:
                keys = "Ctrl+C Cancel"
            elif self.comparison and not self.text:
                keys = "a Promote   Esc Back   ↑↓ Scroll   / Commands"
            elif self.report and not self.text:
                keys = "↑↓ Scroll   PgUp PgDn   Esc Browser   / Commands   Ctrl+D Exit"
            elif self.action == "script":
                keys = "Enter Continue   Tab Complete   Esc Back"
            elif self.action == "save":
                keys = "Enter Record   Esc Cancel"
            else:
                keys = (
                    "↑↓ Select   Enter Open   Tab Complete   Esc Back   F1 Help   Ctrl+D Exit"
                    if width >= 75
                    else "↑↓ Move   Enter Open   Esc Back   ^D Exit"
                )
            return [("class:muted", "  " + keys)]

        def startup() -> None:
            self.app.create_background_task(self.scan())
            self.check(False)

        body = Window(
            FormattedTextControl(draw),
            wrap_lines=False,
            always_hide_cursor=True,
            char=" ",
        )
        prompt = Window(
            BufferControl(
                buffer=self.buffer,
                input_processors=[BeforeInput([("class:mint", "  ◆  ")])],
            ),
            height=1,
            style="class:input",
        )
        keys = Window(
            FormattedTextControl(footer), height=1, wrap_lines=False, char=" "
        )
        self.app = Application(
            layout=Layout(HSplit([body, prompt, keys]), focused_element=prompt),
            style=Style.from_dict(theme("NO_COLOR" in os.environ)),
            key_bindings=self.keys,
            full_screen=True,
            mouse_support=False,
        )
        self.app.ttimeoutlen = 0.1
        self.app.run(pre_run=startup)


def launch(*, show_brand: bool = True) -> None:
    Workspace(show_brand).run()
