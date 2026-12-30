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


def reviewed(baseline: str | Path, candidate: str | Path) -> Workspace:
    ui = Workspace()
    asyncio.run(ui._run(["diff", str(baseline), str(candidate)]))
    assert ui.comparison
    return ui


def keys(ui: Workspace, text: str) -> None:
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text(text + "\x04")
        ui.run()


def test_aligned_changes_and_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVALTRACE_NO_UPDATE_CHECK", "1")

    def tool(name: str, **kwargs) -> ToolCallEvent:
        return ToolCallEvent(id=name, tool_name=name, args={}, **kwargs)

    a, b = tool("stable"), tool("fetch", result="ok")
    updated = tool("fetch", error="Bearer tokenSecret", result="failed")
    retries = [tool("retry")] * 3
    save_json(Cassette(events=[a, b, tool("drop")]), "a.json")
    save_json(Cassette(events=[updated, *retries, a]), "b.json")
    ui = reviewed("a.json", "b.json")
    wide = render(ui, 100, 50)
    assert "BASELINE" in wide and "CANDIDATE" in wide
    assert any(
        "#2 fetch" in row and "│" in row and "#1 fetch" in row
        for row in wide.splitlines()
    )
    assert "Result diffs" in wide and "Error diffs" in wide and "Loop" in wide
    assert "tokenSecret" not in wide
    narrow = render(ui, 45, 60)
    assert "Baseline   #2 fetch" in narrow and "Candidate  #1 fetch" in narrow
    assert "│" not in narrow
    for key, present, absent in [
        ("2", "drop", "stable"),
        ("3", "fetch", "retry"),
        ("4", "retry", "fetch"),
        ("5", "No cost increase", "retry"),
        ("1", "stable", "No cost increase"),
    ]:
        keys(ui, key)
        text = render(ui, 100, 60)
        assert present in text and absent not in text


def test_diff_masks_payloads_and_paths(imported_traces) -> None:
    old, new, secrets = imported_traces
    ui = reviewed(old, new)
    for width in (52, 110):
        text = render(ui, width, 100)
        assert "Argument diffs" in text and "[REDACTED]" in text
        assert not any(secret in text for secret in secrets)
    ui.confirming = True
    prompt = render(ui)
    assert "[y/N]" in prompt and not any(secret in prompt for secret in secrets)


def test_cost_filter_and_toggle(baseline, candidate, monkeypatch) -> None:
    monkeypatch.setenv("EVALTRACE_NO_UPDATE_CHECK", "1")
    ui = reviewed(baseline, candidate)
    keys(ui, "5")
    text = render(ui)
    assert "+10.00%" in text and "$0.01" in text and "$0.011" in text
    assert "read_index" not in text
    keys(ui, "5")
    assert "read_index" in render(ui)


@pytest.mark.parametrize("answer", ["n", "\r", "\x1b", "\x03", "y"])
def test_promotion_keys(baseline, candidate, answer, monkeypatch) -> None:
    monkeypatch.setenv("EVALTRACE_NO_UPDATE_CHECK", "1")
    old, new = Path(baseline), Path(candidate)
    original, proposed = old.read_bytes(), new.read_bytes()
    ui = reviewed(old, new)
    keys(ui, "a" + answer)
    assert not ui.confirming
    assert new.read_bytes() == proposed
    if answer == "y":
        assert old.read_bytes() == proposed
        assert "Promoted" in ui.hint
    else:
        assert old.read_bytes() == original
        assert "Cancelled" in ui.hint


@pytest.mark.parametrize("change", ["alias", "baseline", "candidate", "replace"])
def test_promotion_refuses_unsafe_changes(
    baseline, candidate, change, monkeypatch
) -> None:
    old, new = Path(baseline), Path(candidate)
    if change == "alias":
        new.unlink()
        new.hardlink_to(old)
    ui = reviewed(old, new)
    if change == "baseline":
        old.write_bytes(b"changed")
    if change == "candidate":
        new.write_bytes(b"changed")
    if change == "replace":
        monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError()))
    original = {p: p.read_bytes() for p in old.parent.iterdir() if p.is_file()}
    ui.confirming = True
    ui.confirm_promotion(True)
    assert "Not promoted" in ui.hint
    assert {p: p.read_bytes() for p in old.parent.iterdir() if p.is_file()} == original


def test_custom_policy_masking_labels_preserves_event_indices(repeated: str) -> None:
    save_json(Cassette(), "empty.json")
    Path("mask.yaml").write_text("custom_redaction_patterns: ['Added|Loop|gamma']")
    ui = Workspace()
    asyncio.run(
        ui._run(
            [
                "diff",
                "--policy=mask.yaml",
                "empty.json",
                repeated,
                "--format",
                "terminal",
            ]
        )
    )
    ui.filter_key = "4"
    output = render(ui, 100, 30)
    assert output.count("read_index") == 3
    assert "Added" not in output and "gamma" not in output


def test_workspace_diff_file_export_stays_on_cli(baseline: str, candidate: str) -> None:
    ui = Workspace()
    ui.app = Mock()
    asyncio.run(
        ui._run(
            ["diff", baseline, candidate, "--format", "json", "--output", "diff.json"]
        )
    )
    assert ui.comparison is None
    assert json.loads(Path("diff.json").read_text())["arg_diffs"]
