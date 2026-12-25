"""Run real pytest sessions to exercise installed pytest11 discovery."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from evaltrace.schema import load_json

_TEST = """
from pathlib import Path

from evaltrace.recorder import trace


@trace
def lookup(partition):
    with Path("live.log").open("a") as log:
        log.write(partition)
    return {"room": "payload-42"}


def test_lookup(evaltrace_cassette):
    assert evaltrace_cassette == Path.cwd() / "tests/cassettes/test_lookup.json"
    assert lookup("alpha") == {"room": "payload-42"}


def test_without_fixture():
    assert True
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_agent.py").write_text(_TEST)
    return tmp_path


def _pytest(project: Path, *args: str, expected: int = 0) -> str:
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"):
        env.pop(key, None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *args],
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
    )
    assert result.returncode == expected, result.stdout
    return result.stdout


def test_record_then_replay(project: Path) -> None:
    _pytest(project, "--evaltrace-mode=record")
    folder = project / "tests/cassettes"
    path = folder / "test_lookup.json"
    assert list(folder.iterdir()) == [path]
    (event,) = load_json(path).events
    assert event.tool_name == "lookup"
    assert event.args == {"partition": "alpha"}
    assert event.result == {"room": "payload-42"}
    original = path.read_bytes()
    assert (project / "live.log").read_text() == "alpha"

    _pytest(project, "--evaltrace-mode=replay")
    assert (project / "live.log").read_text() == "alpha"
    assert path.read_bytes() == original


@pytest.mark.parametrize("args", [(), ("--evaltrace-mode=off",)])
def test_off_runs_live_without_creating_cassettes(
    project: Path, args: tuple[str, ...]
) -> None:
    _pytest(project, *args)
    assert (project / "live.log").read_text() == "alpha"
    assert not (project / "tests/cassettes").exists()


def test_missing_replay_never_calls_live_tool(project: Path) -> None:
    output = _pytest(project, "--evaltrace-mode=replay", expected=1)
    assert "test_lookup.json" in output
    assert not (project / "live.log").exists()
