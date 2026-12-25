import asyncio
from pathlib import Path

import pytest

from evaltrace.recorder import record, trace
from evaltrace.replayer import CassetteMismatchError, replay


def test_strict_sync_async_and_errors_without_live_calls(tmp_path: Path) -> None:
    path = tmp_path / "calls.json"
    live = []

    @trace
    def search(filters: dict[str, int], token: str) -> list[int]:
        live.append("search")
        return list(filters.values())

    @trace
    async def reserve(room: int) -> str:
        live.append("reserve")
        if room < 0:
            raise ValueError("invalid room")
        return f"booked {room}"

    async def run() -> None:
        with record(path):
            search({"b": 2, "a": 1}, "original")
            with pytest.raises(ValueError):
                await reserve(-1)
            await reserve(2)

        live.clear()
        with replay(path):
            assert search(token="changed", filters={"a": 1, "b": 2}) == [2, 1]
            with pytest.raises(ValueError, match="^invalid room$"):
                await reserve(-1)
            assert await reserve(room=2) == "booked 2"
        assert live == []

    asyncio.run(run())


@pytest.mark.parametrize("change", ["args", "tool", "order"])
def test_strict_mismatch(tmp_path: Path, change: str) -> None:
    path = tmp_path / "strict.json"
    live = []

    @trace
    def first(value: int | bool) -> None:
        live.append("first")

    @trace
    def second(value: int) -> None:
        live.append("second")

    with record(path):
        first(1)
        second(2)

    live.clear()
    with pytest.raises(CassetteMismatchError) as caught, replay(path):
        if change == "args":
            first(True)
        elif change == "tool":
            second(1)
        else:
            second(2)

    message = str(caught.value)
    assert """Expected tool_name='first', args={"value": 1}""" in message
    tool = "first" if change == "args" else "second"
    value = {"args": "true", "tool": "1", "order": "2"}[change]
    assert f"""Actual tool_name='{tool}', args={{"value": {value}}}""" in message
    assert live == []


def test_fuzzy_reorders_and_consumes_each_match_once(tmp_path: Path) -> None:
    path = tmp_path / "fuzzy.json"
    live = []

    @trace
    def lookup(city: str, request_id: str, details: list[dict[str, int]]) -> int:
        live.append(city)
        return len(live)

    with record(path):
        lookup("Rome", "one", [{"timestamp": 1}])
        lookup("Lima", "two", [{"uuid": 2}])
        lookup("Rome", "three", [{"timestamp": 3}])

    live.clear()
    with replay(path, mode="fuzzy"):
        assert lookup("Lima", "new", [{"uuid": 0}]) == 2
        assert lookup("Rome", "new", [{}]) == 1
        assert lookup("Rome", "new", [{"timestamp": 4}]) == 3
        with pytest.raises(CassetteMismatchError, match="end of cassette"):
            lookup("Rome", "new", [{}])
    assert live == []


def test_volatile_keys_and_stable_fields(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"

    @trace
    def fetch(city: str, nonce: int) -> str:
        return city

    with record(path):
        fetch("Pune", 1)
    with pytest.raises(CassetteMismatchError), replay(path, "fuzzy"):
        fetch("Pune", 2)
    with (
        pytest.raises(CassetteMismatchError),
        replay(path, "fuzzy", volatile_keys={"nonce"}),
    ):
        fetch("Bath", 2)
    with replay(path, "fuzzy", volatile_keys={"nonce"}):
        assert fetch("Pune", 2) == "Pune"


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_missing_calls_and_context_cleanup(tmp_path: Path, mode: str) -> None:
    path = tmp_path / "missing.json"
    live = []

    @trace
    def ping() -> None:
        live.append(1)

    with record(path):
        ping()
    with (
        pytest.raises(CassetteMismatchError, match="end of replay"),
        replay(path, mode),
    ):
        pass
    ping()
    assert live == [1, 1]


def test_invalid_mode_fails_before_execution(tmp_path: Path) -> None:
    with (
        pytest.raises(ValueError, match="mode"),
        replay(tmp_path / "missing.json", "unknown"),
    ):
        pytest.fail("invalid replay entered")


def test_key_error_and_unknown_exception_text(tmp_path: Path) -> None:
    path = tmp_path / "errors.json"

    class BookingError(Exception):
        pass

    @trace
    def book(room: str) -> None:
        if room == "missing":
            raise KeyError(room)
        raise BookingError("full")

    with record(path):
        with pytest.raises(KeyError):
            book("missing")
        with pytest.raises(BookingError):
            book("occupied")

    with replay(path):
        with pytest.raises(KeyError) as caught:
            book("missing")
        assert caught.value.args == ("missing",)
        with pytest.raises(RuntimeError, match="^BookingError: full$"):
            book("occupied")
