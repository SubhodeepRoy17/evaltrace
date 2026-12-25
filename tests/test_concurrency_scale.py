"""Deterministic concurrency, scale and portability checks for the public SDK."""

import asyncio
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from time import process_time

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.diff import diff_cassettes
from evaltrace.formatters import format_json
from evaltrace.recorder import record, trace
from evaltrace.replayer import replay
from evaltrace.schema import load_json, save_json


def test_gather_preserves_invocation_order_and_outcomes(tmp_path: Path) -> None:
    path = tmp_path / "gather.json"
    size = 64
    completed = []

    async def run() -> None:
        # Every live call starts before any can finish. Release them in reverse.
        gates = [asyncio.Event() for _ in range(size)]
        gates[-1].set()

        @trace
        async def fetch(index: int) -> dict[str, int]:
            await gates[index].wait()
            completed.append(index)
            if index:
                gates[index - 1].set()
            if index % 7 == 0:
                raise ValueError(f"failed {index}")
            return {"index": index}

        async def batch() -> None:
            async with asyncio.timeout(10):
                outcomes = await asyncio.gather(
                    *(fetch(i) for i in range(size)), return_exceptions=True
                )
            for index, outcome in enumerate(outcomes):
                if index % 7:
                    assert outcome == {"index": index}
                else:
                    assert isinstance(outcome, ValueError)
                    assert str(outcome) == f"failed {index}"

        with record(path):
            await batch()
        with replay(path):
            await batch()

    asyncio.run(run())
    assert completed == list(reversed(range(size)))
    events = load_json(path).events
    assert len(events) == size
    for i, event in enumerate(events):
        assert event.id == str(i + 1) and event.args == {"index": i}
        assert event.error == (None if i % 7 else f"ValueError: failed {i}")
        assert event.result == ({"index": i} if i % 7 else None)


def test_overlapping_tasks_isolate_record_and_replay_sessions(tmp_path: Path) -> None:
    live = []

    @trace
    async def lookup(owner: int) -> int:
        live.append(owner)
        await asyncio.sleep(0)
        return owner

    async def run() -> None:
        barrier = asyncio.Barrier(8)

        async def worker(owner: int) -> None:
            path = tmp_path / f"{owner}.json"
            for session in (record, replay):
                with session(path):
                    await barrier.wait()
                    assert await lookup(owner) == owner
                    await barrier.wait()
            (event,) = load_json(path).events
            assert event.args == {"owner": owner} and event.result == owner

        async with asyncio.timeout(10):
            await asyncio.gather(*(worker(i) for i in range(barrier.parties)))

    asyncio.run(run())
    assert sorted(live) == list(range(8))


def test_large_cassette_round_trip_and_redacted_report(tmp_path: Path) -> None:
    size = 1200
    original = tmp_path / "baseline.json"
    candidate = tmp_path / "candidate.json"

    @trace
    def search(index: int, token: str) -> dict[str, int]:
        return {"rank": index}

    start = process_time()
    with record(original):
        for i in range(size):
            search(i, "fake-token")
    assert "fake-token" not in original.read_text(encoding="utf-8")
    baseline = load_json(original)
    assert len(baseline.events) == size
    changed = baseline.model_copy(deep=True)
    for i, event in enumerate(changed.events):
        assert event.args == {"index": i, "token": "[REDACTED]"}
        # Simulate an external candidate containing unredacted values.
        event.result = {"rank": i + 1, "password": f"private-{i}"}
    save_json(changed, candidate)
    report = diff_cassettes(baseline, load_json(candidate))
    output = format_json(report)
    data = json.loads(output)
    # A generous CPU budget catches gross slowdowns without timing CI scheduling.
    assert process_time() - start < 10
    assert data["passed"] and not data["arg_diffs"] and not data["loops_detected"]
    assert len(data["result_diffs"]) == size * 2
    assert "private-" not in output and "fake-token" not in output
    for i in range(size):
        password, rank = data["result_diffs"][2 * i : 2 * i + 2]
        assert password["path"] == "/password" and password["after"] == "[REDACTED]"
        assert rank["baseline_index"] == rank["candidate_index"] == i
        assert (rank["path"], rank["before"], rank["after"]) == ("/rank", i, i + 1)


@pytest.mark.parametrize("style", [PurePosixPath, PureWindowsPath])
@pytest.mark.parametrize("no_color", [False, True])
def test_relative_paths_and_utf8_piped_inspect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    style: type[PurePosixPath] | type[PureWindowsPath],
    no_color: bool,
) -> None:
    monkeypatch.chdir(tmp_path)
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        monkeypatch.delenv("NO_COLOR", raising=False)
    # Backslashes are literal characters on POSIX. Respect the host's pathlib rules.
    relative = str(style("traces", "été 東京.json"))
    native = Path(relative)
    payload = "München • नमस्ते • 🚀"

    @trace(name="検索")
    def echo(text: str) -> str:
        return text

    with record(native):
        echo(payload)
    assert native.is_file() and payload in native.read_bytes().decode("utf-8")
    with replay(relative):
        assert echo(payload) == payload
    result = CliRunner().invoke(app, ["inspect", relative, "--full"], color=True)
    assert result.exit_code == 0, result.output
    assert "検索" in result.output and result.output.count(payload) == 2
    assert "\x1b" not in result.output
