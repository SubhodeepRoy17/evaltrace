"""Exercise isolated sessions and explicitly shared contexts under contention."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from threading import Barrier
from time import sleep
from typing import Literal, ParamSpec, TypeVar

import pytest

from evaltrace import recorder, replayer
from evaltrace.policy import Policy
from evaltrace.recorder import record, trace
from evaltrace.replayer import CassetteMismatchError, RateLimitError, replay
from evaltrace.schema import Cassette, ToolCallEvent, load_json, save_json

_P = ParamSpec("_P")
_T = TypeVar("_T")
_WORKERS = 8


def yield_after(func: Callable[_P, _T]) -> Callable[_P, _T]:
    """Give peers a chance to run between selection and commit, without a timer."""

    def invoke(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        result = func(*args, **kwargs)
        sleep(0)
        return result

    return invoke


def shared_workers(worker: Callable[[int], _T]) -> list[_T]:
    """Propagate the caller's session using a distinct Context per thread."""
    ready = Barrier(_WORKERS, timeout=10)

    def run(index: int) -> _T:
        ready.wait()
        return worker(index)

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        futures = [pool.submit(copy_context().run, run, i) for i in range(_WORKERS)]
        return [future.result() for future in futures]


def test_gather_fuzzy_replay_with_failing_sibling(tmp_path: Path) -> None:
    path = tmp_path / "async.json"
    live = []

    async def exercise() -> None:
        started = asyncio.Barrier(_WORKERS)

        @trace(metadata=lambda index: {"owner": index})
        async def fetch(index: int) -> str:
            live.append(index)
            await started.wait()
            if index == 3:
                raise ValueError("failed 3")
            return f"result-{index}"

        async def batch(order: range) -> None:
            outcomes = await asyncio.gather(
                *(fetch(i) for i in order), return_exceptions=True
            )
            for i, outcome in zip(order, outcomes, strict=True):
                if i == 3:
                    assert (
                        isinstance(outcome, ValueError) and str(outcome) == "failed 3"
                    )
                else:
                    assert outcome == f"result-{i}"

        async with asyncio.timeout(10):
            with record(path):
                await batch(range(_WORKERS))
            with replay(path, mode="fuzzy"):
                await batch(range(_WORKERS - 1, -1, -1))

    asyncio.run(exercise())
    assert sorted(live) == list(range(_WORKERS))
    events = load_json(path).events
    assert len(events) == _WORKERS
    for event in events:
        index = event.args["index"]
        assert event.metadata == {"owner": index}
        assert event.error == ("ValueError: failed 3" if index == 3 else None)
        assert event.result == (None if index == 3 else f"result-{index}")


def test_thread_pool_isolates_sessions_and_restores_context(tmp_path: Path) -> None:
    barrier = Barrier(_WORKERS, timeout=10)

    @trace
    def identify(owner: int) -> int:
        return owner

    def worker(owner: int) -> None:
        path = tmp_path / f"{owner}.json"
        with record(path) as cassette:
            barrier.wait()
            assert identify(owner) == owner
            barrier.wait()
        with replay(path):
            barrier.wait()
            assert identify(owner) == owner
            barrier.wait()
        # Neither the recorder nor an exhausted player should survive context exit.
        assert identify(-1) == -1
        assert len(cassette.events) == 1
        (event,) = load_json(path).events
        assert (event.id, event.args, event.result) == ("1", {"owner": owner}, owner)

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        list(pool.map(worker, range(_WORKERS)))


def test_shared_recording_reserves_ids_without_serializing_live_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Switch after the ID is chosen but before the list append.
    monkeypatch.setattr(recorder, "ToolCallEvent", yield_after(ToolCallEvent))
    path = tmp_path / "shared.json"
    barrier = Barrier(_WORKERS, timeout=10)

    @trace
    def compute(owner: int, step: int) -> int:
        # This cannot complete if the recorder holds its lock during execution.
        barrier.wait()
        if owner == 1 and step == 2:
            raise LookupError("missing")
        return owner * 100 + step

    def worker(owner: int) -> None:
        for step in range(16):
            if owner == 1 and step == 2:
                with pytest.raises(LookupError, match="missing"):
                    compute(owner, step)
            else:
                assert compute(owner, step) == owner * 100 + step

    with record(path):
        shared_workers(worker)
    events = load_json(path).events
    assert [e.id for e in events] == [str(i + 1) for i in range(16 * _WORKERS)]
    for step in range(16):
        group = events[step * _WORKERS : (step + 1) * _WORKERS]
        assert {e.args["owner"] for e in group} == set(range(_WORKERS))
        assert all(e.args["step"] == step for e in group)
    with replay(path, mode="fuzzy"):
        shared_workers(worker)


def test_independent_replays_read_one_file_with_private_cursors(tmp_path: Path) -> None:
    path = tmp_path / "one.json"
    barrier = Barrier(_WORKERS, timeout=10)

    @trace
    def read(index: int) -> int:
        return index

    with record(path):
        for i in range(4):
            read(i)
    original = path.read_bytes()

    def worker(owner: int) -> None:
        rules = [
            {
                "tool_name": "read",
                "error_type": "rate_limit",
                "on_call_index": owner % 4,
            }
        ]
        with replay(path, fault_rules=rules):
            for index in range(4):
                barrier.wait()
                if index == owner % 4:
                    with pytest.raises(RateLimitError):
                        read(index)
                else:
                    assert read(index) == index

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        list(pool.map(worker, range(_WORKERS)))
    assert path.read_bytes() == original


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_contended_replay_consumes_each_result_once(
    tmp_path: Path,
    mode: Literal["strict", "fuzzy"],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Switch while comparing a candidate, before removing it from the deque.
    monkeypatch.setattr(replayer, "_canonical", yield_after(replayer._canonical))
    path = tmp_path / "cursor.json"
    steps = 32
    size = steps * _WORKERS
    events = [
        ToolCallEvent(id=str(i), tool_name="next_value", args={}, result=i)
        for i in range(size)
    ]
    save_json(Cassette(events=events), path)

    @trace
    def next_value() -> int:
        pytest.fail("live execution in replay")

    def worker(_: int) -> list[int]:
        return [next_value() for _ in range(steps)]

    with replay(path, mode=mode):
        batches = shared_workers(worker)
        assert sorted(i for batch in batches for i in batch) == list(range(size))
        with pytest.raises(CassetteMismatchError, match="end of cassette"):
            next_value()


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_concurrent_mismatches_are_private_and_do_not_consume_calls(
    tmp_path: Path, mode: Literal["strict", "fuzzy"]
) -> None:
    path = tmp_path / "external.json"
    expected = {
        "contact": "recorded@example.org",
        "password": "raw-password",
        "header": "Bearer raw-token",
        "key": "sk-original",
    }
    event = ToolCallEvent(id="1", tool_name="sk-tool", args={"data": expected})
    save_json(Cassette(events=[event]), path)

    @trace(name="sk-tool")
    def check(data: dict[str, str | int]) -> str:
        pytest.fail("live execution in replay")

    def mismatch(owner: int) -> str:
        with pytest.raises(CassetteMismatchError) as caught:
            check(
                {
                    "owner": owner,
                    "password": "live-password",
                    "contact": "caller@example.org",
                    "header": "Bearer live-token",
                    "account": "tenant-123",
                    "ssn": "123-45-6789",
                }
            )
        return str(caught.value)

    policy = Policy(custom_redaction_patterns=[r"tenant-\d+"])
    with (
        pytest.raises(CassetteMismatchError, match="end of replay"),
        replay(path, mode=mode, policy=policy),
    ):
        messages = shared_workers(mismatch)
        for owner, message in enumerate(messages):
            expected_text, actual_text = message.split("\nActual ")
            assert expected_text.startswith("Expected tool_name=")
            assert '"password": "[REDACTED]"' in expected_text
            assert f'"owner": {owner}' in actual_text
            assert '"contact": "[REDACTED]"' in actual_text
            for secret in (
                "example.org",
                "raw-password",
                "raw-token",
                "sk-original",
                "sk-tool",
                "live-password",
                "live-token",
                "tenant-123",
                "123-45-6789",
            ):
                assert secret not in message
        # The original imported call remains first after every failed attempt.
        assert mismatch(_WORKERS).split("\nActual ")[0] == expected_text


def test_cancellation_restores_session_in_same_task(tmp_path: Path) -> None:
    interrupted = tmp_path / "interrupted.json"
    healthy = tmp_path / "healthy.json"
    live = []

    @trace
    async def fetch(index: int) -> int:
        live.append(index)
        if index == 0:
            task = asyncio.current_task()
            assert task is not None
            task.cancel("Bearer cancelled-token")
            await asyncio.sleep(0)
        return index

    async def exercise() -> None:
        with pytest.raises(asyncio.CancelledError), record(interrupted):
            await fetch(0)
        assert recorder._active.get() is None
        (event,) = load_json(interrupted).events
        assert event.error == "CancelledError: [REDACTED]"
        assert event.result is None

        with record(healthy):
            await fetch(1)
            await fetch(2)
        with pytest.raises(asyncio.CancelledError), replay(healthy):
            assert await fetch(1) == 1
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            await asyncio.sleep(0)
        assert replayer._active_replay.get() is None
        with replay(healthy):
            assert [await fetch(i) for i in (1, 2)] == [1, 2]

    asyncio.run(exercise())
    assert live == [0, 1, 2]


def test_children_cannot_mutate_closed_sessions(tmp_path: Path) -> None:
    path = tmp_path / "children.json"
    live = []

    class Abort(BaseException):
        pass

    async def exercise() -> None:
        started = asyncio.Event()
        resume = asyncio.Event()

        @trace
        def identify(index: int) -> int:
            live.append(index)
            return index

        @trace
        async def delayed() -> int:
            started.set()
            await resume.wait()
            return identify(2)

        with pytest.raises(Abort), record(path) as cassette:
            child = asyncio.create_task(delayed())
            await started.wait()
            identify(1)
            raise Abort()
        resume.set()
        assert await child == 2
        assert recorder._active.get() is None
        assert load_json(path) == cassette
        assert [e.result for e in cassette.events] == [1]

        async def inherited() -> int:
            await resume.wait()
            return identify(1)

        resume.clear()
        with pytest.raises(Abort), replay(path):
            late = asyncio.create_task(inherited())
            raise Abort()
        resume.set()
        with pytest.raises(CassetteMismatchError, match="closed"):
            await late
        assert replayer._active_replay.get() is None
        with replay(path):
            assert identify(1) == 1

    asyncio.run(exercise())
    assert live == [1, 2]


def test_interleaved_sync_async_isolated_sessions(tmp_path: Path) -> None:
    live = []
    together = asyncio.Barrier(_WORKERS)

    @trace
    def sync_step(owner: int) -> int:
        live.append(("sync", owner))
        return owner

    async def worker(owner: int) -> None:
        path = tmp_path / f"mixed-{owner}.json"
        started = asyncio.Event()
        resume = asyncio.Event()

        @trace
        async def async_step(index: int) -> int:
            live.append(("async", index))
            started.set()
            await resume.wait()
            return index * 2

        with record(path):
            first = asyncio.create_task(async_step(owner))
            await started.wait()
            await together.wait()
            assert sync_step(owner) == owner
            resume.set()
            assert await first == owner * 2
        assert [e.tool_name for e in load_json(path).events] == [
            "async_step",
            "sync_step",
        ]
        with replay(path):
            assert await async_step(owner) == owner * 2
            await together.wait()
            assert sync_step(owner) == owner

    async def exercise() -> None:
        async with asyncio.timeout(10):
            await asyncio.gather(*(worker(i) for i in range(_WORKERS)))

    asyncio.run(exercise())
    assert sorted(live) == [(k, i) for k in ("async", "sync") for i in range(_WORKERS)]


def test_thread_contention_with_redacted_failures(tmp_path: Path) -> None:
    path = tmp_path / "contended.json"
    steps = 64
    live = []

    @trace
    def work(index: int, password: str) -> int:
        live.append(index)
        if index % 7 == 0:
            raise ValueError("denied Bearer private-token for user@example.org")
        return index

    def batch(owner: int) -> None:
        for index in range(owner, steps * _WORKERS, _WORKERS):
            if index % 7 == 0:
                with pytest.raises(ValueError, match="denied") as exc:
                    work(index, "private-password")
                if replayer._active_replay.get() is not None:
                    assert "private-token" not in str(exc.value)
                    assert "user@example.org" not in str(exc.value)
            else:
                assert work(index, "private-password") == index

    with record(path):
        shared_workers(batch)
    raw = path.read_text(encoding="utf-8")
    assert all(
        value not in raw
        for value in ("private-token", "private-password", "user@example.org")
    )
    events = load_json(path).events
    assert [e.id for e in events] == [str(i + 1) for i in range(steps * _WORKERS)]
    assert sorted(e.args["index"] for e in events) == list(range(steps * _WORKERS))
    with replay(path, mode="fuzzy"):
        shared_workers(batch)
    assert sorted(live) == list(range(steps * _WORKERS))


def test_plain_thread_pool_propagates_sessions_and_restores_workers(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pool.json"
    original = ThreadPoolExecutor.submit
    calls = []

    @trace
    def tool(value: int) -> int:
        calls.append(value)
        return value

    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(tool, 0).result() == 0
        with record(path):
            assert pool.submit(tool, 1).result() == 1
            assert pool.submit(lambda: tool(2)).result() == 2
        assert len(load_json(path).events) == 2
        with replay(path):
            assert pool.submit(tool, 1).result() == 1
            with pytest.raises(CassetteMismatchError):
                pool.submit(tool, 3).result()
            assert pool.submit(lambda: tool(2)).result() == 2
        assert pool.submit(tool, 4).result() == 4
    assert calls == [0, 1, 2, 4]
    assert ThreadPoolExecutor.submit is original


def test_overlapping_sessions_share_pool_without_leaking(tmp_path: Path) -> None:
    @trace
    def tool(index: int) -> int:
        pytest.fail("live tool during replay")

    barrier = Barrier(2, timeout=10)
    with ThreadPoolExecutor(2) as workers, ThreadPoolExecutor(2) as callers:

        def exercise(index: int) -> int:
            path = tmp_path / f"{index}.json"
            event = ToolCallEvent(
                id="1", tool_name="tool", args={"index": index}, result=index
            )
            save_json(Cassette(events=[event]), path)
            with replay(path):
                barrier.wait()
                return workers.submit(tool, index).result()

        assert list(callers.map(exercise, [1, 2])) == [1, 2]
