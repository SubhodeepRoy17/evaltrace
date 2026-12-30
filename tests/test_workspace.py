"""Offline tests for the terminal workspace and its PyPI notification boundary."""

import asyncio
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from packaging.version import Version
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.styles import Style
from typer.testing import CliRunner

from evaltrace import __version__, updates, workspace
from evaltrace.cli import app
from evaltrace.schema import Cassette, ToolCallEvent, save_json
from evaltrace.workspace import Workspace, arguments, discover, flags
from evaltrace.workspace_view import screen, theme


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("EVALTRACE_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(
        updates,
        "urlopen",
        Mock(side_effect=AssertionError("Unexpected network access")),
    )


def test_update_cache_expiry_and_manual_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def response(version: str) -> io.BytesIO:
        return io.BytesIO(json.dumps({"info": {"version": version}}).encode())

    fetch = Mock(side_effect=[response("1.10.0"), response("2.0.0"), response("2.1.0")])
    monkeypatch.setattr(updates, "urlopen", fetch)
    assert updates.latest() == updates.latest() == Version("1.10.0")
    fetch.assert_called_once_with("https://pypi.org/pypi/evaltrace/json", timeout=3)
    os.utime(updates._cache_path(), (1, 1))
    assert updates.latest() == Version("2.0.0")
    assert updates.latest(refresh=True) == Version("2.1.0")


@pytest.mark.parametrize(
    "value", [b"{}", b"invalid", b'{"info":{"version":"1.5rc1"}}', TimeoutError()]
)
def test_update_check_offline_or_invalid(
    value: bytes | Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = (
        Mock(return_value=io.BytesIO(value))
        if isinstance(value, bytes)
        else Mock(side_effect=value)
    )
    monkeypatch.setattr(updates, "urlopen", fetch)
    assert updates.latest() is None
    assert not updates._cache_path().exists()


@pytest.mark.parametrize("name", ["CI", "EVALTRACE_NO_UPDATE_CHECK"])
def test_disabled_updates_never_contact_pypi(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, "1")
    assert updates.latest(refresh=True) is None
    updates.urlopen.assert_not_called()


def test_only_interactive_no_args_opens_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = Mock()
    monkeypatch.setattr(workspace, "launch", launch)
    runner = CliRunner()
    assert "Usage:" in runner.invoke(app, []).output
    launch.assert_not_called()
    # Simulate an interactive terminal while leaving the real streams untouched.
    stdin, stdout = io.StringIO(), io.StringIO()
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    app(args=[], prog_name="evaltrace", standalone_mode=False)
    launch.assert_called_once_with(show_brand=True)
    launch.reset_mock()
    for args in (["--help"], ["version"], ["init"]):
        app(args=args, prog_name="evaltrace", standalone_mode=False)
    monkeypatch.setenv("CI", "true")
    app(args=[], prog_name="evaltrace", standalone_mode=False)
    launch.assert_not_called()


def test_workspace_starts_and_exits_with_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVALTRACE_NO_UPDATE_CHECK", "1")
    ui = Workspace()
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("/help\r/exit\r")
        ui.run()
    assert ui.history == ["/help", "/exit"]


def render(ui: Workspace, columns: int = 105, rows: int = 22) -> str:
    parts = screen(ui, columns, rows)
    for mono in (False, True):
        style = Style.from_dict(theme(mono))
        for name, _ in parts:
            style.get_attrs_for_style_str(name)
    return "".join(value for _, value in parts)


def test_discovery_masks_labels_and_handles_invalid_files() -> None:
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['tenant-[0-9]+']")
    event = ToolCallEvent(
        id="1",
        tool_name="read tenant-12",
        args={"password": "secretCanary"},
        result="hiddenCanary",
        latency_ms=15.0,
    )
    save_json(Cassette(events=[event]), "tests/cassettes/one/sk-testKey.json")
    Path("cassettes").mkdir()
    Path("cassettes/broken.json").write_text("invalid")
    ui = Workspace()
    ui.project, ui.policy, ui.entries = discover()
    ui.index = 1
    text = render(ui)
    assert "INVALID" in text and "read [REDACTED]" in text and "15.0" in text
    assert all(part not in text for part in ("Canary", "sk-testKey", "tenant-12"))
    assert "LATENCY ms" not in render(ui, 65, 16)
    assert "Resize" in render(ui, 24, 7)
    Path("evaltrace.yaml").write_text("max_loops: -1")
    assert discover()[1:] == ("Invalid policy", [])


def test_commands_filtering_and_benchmark() -> None:
    ui = Workspace()
    ui.execute = Mock()
    for path in ("first run", "second", "third"):
        save_json(Cassette(), f"cassettes/{path}.json")
    ui.project, ui.policy, ui.entries = discover()
    ui.dispatch("/diff")
    ui.select()
    assert "SELECT CANDIDATE" in render(ui)
    ui.fill("THIRD")
    ui.select()
    files = [str(e.path) for e in ui.entries]
    ui.execute.assert_called_once_with(["diff", files[0], files[2]])
    ui.dispatch("/benchmark")
    ui.select()
    ui.execute.assert_called_with(["compare-many", *files])
    ui.dispatch("/diff --watch a b")
    assert "separate terminal" in ui.hint
    ui.fill("/d")
    assert ui.suggestions == ["diff", "doctor"]
    assert "--format" in flags("diff")
    assert arguments(r'/inspect "C:\test path\a.json" --full') == [
        "inspect",
        r"C:\test path\a.json",
        "--full",
    ]


def test_background_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    ui = Workspace()
    ui.app = Mock()
    monkeypatch.setattr(updates, "latest", lambda **kw: Version("99.0"))

    async def check() -> None:
        ui.check(False)
        async with asyncio.timeout(5):
            while ui.checking:
                await asyncio.sleep(0.01)

    asyncio.run(check())
    assert "99.0 available" in render(ui)
    assert "pip install --upgrade evaltrace" in ui.notice
    assert __version__ in render(ui)


def test_actual_report_survives_running_frame_and_resize(
    baseline: str, candidate: str
) -> None:
    ui = Workspace()
    ui.app = Mock()
    Path("evaltrace.yaml").write_text("fail_on_argument_change: true")

    async def run() -> None:
        ui.app.create_background_task = asyncio.create_task
        ui.dispatch(f'/diff "{baseline}" "{candidate}"')
        assert "RUNNING" in render(ui)
        await ui.task

    asyncio.run(run())
    assert ui.status == 1
    assert "Argument diffs" in render(ui)
    assert "EXIT 1" in render(ui, 55, 22)
    assert "FAIL" in render(ui)
