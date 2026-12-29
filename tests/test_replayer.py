import asyncio
import hmac
from contextlib import nullcontext
from pathlib import Path
from random import getstate
from unittest.mock import patch

import pytest
from pydantic import SecretStr, ValidationError
from typer.testing import CliRunner

from evaltrace import FaultRule, InjectedFault, RateLimitError
from evaltrace.cli import app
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


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_fault_index_counts_only_matched_tool_calls(tmp_path: Path, mode: str) -> None:
    path = tmp_path / "trace.json"
    live = []

    @trace(name="service.read")
    def read(value: int) -> int:
        live.append(value)
        return value

    @trace
    def other() -> bool:
        return True

    with record(path):
        read(0)
        other()
        read(1)
        read(2)
    original = path.read_bytes()
    rule = FaultRule(
        tool_name="service.read",
        error_type="timeout",
        message="Deadline exceeded",
        on_call_index=1,
    )
    with replay(path, mode=mode, fault_rules=[rule]):
        with pytest.raises(CassetteMismatchError):
            read(99)
        assert read(0) == 0
        assert other()
        with pytest.raises(TimeoutError, match="^Deadline exceeded$"):
            read(1)
        assert read(2) == 2
    assert live == [0, 1, 2]
    assert path.read_bytes() == original


def test_seeded_faults_reset_per_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "trace.json"

    @trace
    def fetch(i: int) -> int:
        return i

    with record(path):
        for i in range(12):
            fetch(i)

    Path("evaltrace.yaml").write_text(
        "fault_seed: 42\nfault_rules:\n"
        "  - tool_name: fetch\n    error_type: rate_limit\n    probability: 0.5\n"
    )

    def failures(seed: int | None = None) -> list[int]:
        triggered = []
        with replay(path, seed=seed):
            for i in range(12):
                try:
                    assert fetch(i) == i
                except RateLimitError as exc:
                    assert isinstance(exc, InjectedFault)
                    assert (
                        str(exc)
                        == f"Injected rate_limit for tool 'fetch' at call index {i}"
                    )
                    triggered.append(i)
        return triggered

    before = getstate()
    assert failures() == failures(42) == failures() == [1, 2, 3, 7, 8, 9, 10]
    assert failures(0) != failures(42)
    assert getstate() == before
    with replay(path, fault_rules=[]):
        assert [fetch(i) for i in range(12)] == list(range(12))


def test_faults_override_recorded_errors_only_when_triggered(tmp_path: Path) -> None:
    path = tmp_path / "failed.json"

    @trace
    async def query() -> None:
        raise LookupError("original")

    with record(path), pytest.raises(LookupError):
        asyncio.run(query())
    rule = {
        "tool_name": "query",
        "error_type": "runtime_error",
        "message": "unavailable",
    }
    with (
        replay(path, fault_rules=[{**rule, "probability": 0}]),
        pytest.raises(LookupError, match="original"),
    ):
        asyncio.run(query())
    with (
        replay(path, fault_rules=[rule]),
        pytest.raises(RuntimeError, match="^unavailable$"),
    ):
        asyncio.run(query())


@pytest.mark.parametrize(
    "field,value",
    [
        ("probability", -0.1),
        ("probability", 1.1),
        ("probability", float("nan")),
        ("on_call_index", -1),
        ("error_type", "unsupported"),
        ("tool_name", " "),
    ],
)
def test_invalid_fault_rule(tmp_path: Path, field: str, value: object) -> None:
    rule = {"tool_name": "query", "error_type": "timeout", field: value}
    with (
        pytest.raises(ValidationError, match=field),
        replay(tmp_path / "missing.json", fault_rules=[rule]),
    ):
        pytest.fail("Invalid fault rule accepted")


@pytest.mark.parametrize("kind", ["timeout", "runtime_error", "rate_limit"])
def test_cli_fault_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("agent.py").write_text(
        "from evaltrace import trace\n"
        "@trace\ndef read():\n    return 'live'\nprint(read())\n"
    )
    runner = CliRunner()
    args = ["trace.json", "agent.py"]
    assert runner.invoke(app, ["record", *args]).exit_code == 0
    result = runner.invoke(
        app, ["replay", *args, "--fault-tool", "read", "--fault-type", kind]
    )
    assert result.exit_code == 1, result.output
    assert result.output.strip() == f"Injected {kind} for tool 'read' at call index 0"
    for flags in (["--fault-type", kind], ["--fault-tool", "read"]):
        bad = runner.invoke(app, ["replay", *args, *flags])
        assert bad.exit_code == 2 and "together" in bad.output


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_mismatch_scrubs_both_calls_and_unconsumed_events(
    imported_traces, mode: str
) -> None:
    from evaltrace.schema import load_json, save_json

    left, _, secrets = imported_traces
    trace_data = load_json(left)
    trace_data.events = trace_data.events[1:2]
    save_json(trace_data, left)

    @trace(name="tenant-456")
    def lookup(payload: dict) -> None:
        pytest.fail("unexpected live call")

    for invoke in (True, False):
        with pytest.raises(CassetteMismatchError) as caught, replay(left, mode):
            if invoke:
                lookup(
                    {
                        "password": "newPass",
                        "contact": "person@example.org",
                        "header": "Bearer rawToken",
                    }
                )
        message = str(caught.value)
        assert "Expected" in message and "Actual" in message and "[REDACTED]" in message
        assert all(secret not in message for secret in secrets)


def test_legacy_pii_masking_does_not_change_replay_matching(tmp_path: Path) -> None:
    path = tmp_path / "calls.json"

    @trace
    def fetch(contact: str) -> str:
        return contact

    # Pre-redaction recordings still compare and replay their exact stored data.
    from evaltrace.schema import Cassette, ToolCallEvent, save_json

    event = ToolCallEvent(
        id="1",
        tool_name="fetch",
        args={"contact": "first@example.org"},
        result="first@example.org",
    )
    save_json(Cassette(events=[event]), path)
    with replay(path):
        with pytest.raises(CassetteMismatchError) as caught:
            fetch("second@example.org")
        assert "example.org" not in str(caught.value)
        assert fetch("first@example.org") == "first@example.org"


def test_unkeyed_strict_replay_preserves_sanitized_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EVALTRACE_FINGERPRINT_KEY", raising=False)
    path = tmp_path / "old.json"

    @trace
    def login(password: str) -> dict[str, str]:
        return {"token": "live-token", "status": "ok"}

    with record(path):
        assert login("before")["token"] == "live-token"
    assert "args_fingerprint" not in path.read_text()
    assert "live-token" not in path.read_text()
    with replay(path):
        assert login("after") == {"token": "[REDACTED]", "status": "ok"}
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", "new-key")
    with replay(path):
        assert login("after")["status"] == "ok"


def test_strict_fingerprints_are_deterministic_and_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evaltrace.schema import load_json

    key = "fake-fingerprint-key"
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", key)
    monkeypatch.chdir(tmp_path)
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['corp-[0-9]+']")
    path = tmp_path / "secure.json"
    live = []

    @trace
    def query(api_key: str, options: list[dict[str, str]]) -> int:
        live.append(1)
        return 42

    fields = {
        "password": "fake-pass",
        "header": "Bearer fake-token",
        "note": "corp-123",
    }
    reordered = dict(reversed(fields.items()))
    with record(path):
        query("fake-api", [fields])
        query(options=[reordered], api_key="fake-api")
    first, second = load_json(path).events
    assert first.args_fingerprint and len(first.args_fingerprint) == 64
    assert first.args_fingerprint == second.args_fingerprint
    assert first.args["api_key"] == "[REDACTED]"
    secrets = [key, "fake-api", "fake-pass", "fake-token", "corp-123"]
    assert all(secret not in path.read_text() for secret in secrets)

    with replay(path):
        for api_key, overrides in [
            ("other-api", {}),
            ("fake-api", {"password": "other-pass"}),
            ("fake-api", {"header": "Bearer other-token"}),
            ("fake-api", {"note": "corp-456"}),
            ("fake-api", {"note": "[REDACTED]"}),
        ]:
            with pytest.raises(CassetteMismatchError, match="fingerprint") as caught:
                query(api_key, [{**fields, **overrides}])
            assert all(
                secret not in str(caught.value)
                for secret in [*secrets, "other-", "corp-456", first.args_fingerprint]
            )
        assert query("fake-api", [reordered]) == 42
        assert query("fake-api", [fields]) == 42
    assert live == [1, 1]


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "unset",
        "empty",
        "spaces",
        "wrong-key",
        "changed-password",
        "changed-api-key",
        "legacy",
    ],
)
def test_replay_requires_fingerprint_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    asynchronous: bool,
    case: str,
) -> None:
    path = tmp_path / "protected.json"
    env = "EVALTRACE_FINGERPRINT_KEY"
    key = "original-test-key"
    wrong_key = "rotated-test-key"
    credentials = {"password": "original-password", "api_key": "original-api-value"}
    live: list[str] = []

    @trace
    def sync_tool(password: str, api_key: str) -> str:
        live.append("sync")
        return "saved"

    @trace
    async def async_tool(password: str, api_key: str) -> str:
        live.append("async")
        return "saved"

    async def invoke(args: dict[str, str]) -> str:
        return await async_tool(**args) if asynchronous else sync_tool(**args)

    async def exercise() -> None:
        if case == "legacy":
            monkeypatch.delenv(env, raising=False)
        else:
            monkeypatch.setenv(env, key)
        with record(path) as cassette:
            await invoke(credentials)
        assert len(live) == 1
        live.clear()
        (event,) = cassette.events
        assert event.args == {"password": "[REDACTED]", "api_key": "[REDACTED]"}
        digest = event.args_fingerprint
        if case == "legacy":
            assert digest is None and "args_fingerprint" not in path.read_text()
        else:
            assert digest

        supplied = credentials.copy()
        if case == "unset":
            monkeypatch.delenv(env)
        elif case in ("empty", "spaces", "wrong-key"):
            monkeypatch.setenv(
                env, {"empty": "", "spaces": "   ", "wrong-key": wrong_key}[case]
            )
        elif case in ("changed-password", "legacy"):
            supplied["password"] = "other-password"
        elif case == "changed-api-key":
            supplied["api_key"] = "other-api-value"

        on_exit = (
            pytest.raises(CassetteMismatchError, match="end of replay")
            if case in ("unset", "empty", "spaces", "wrong-key")
            else nullcontext()
        )
        with on_exit, replay(path, mode):
            if case in ("valid", "legacy"):
                assert await invoke(supplied) == "saved"
            else:
                missing = case in ("unset", "empty", "spaces")
                reason = (
                    "fingerprint key is required" if missing else "fingerprint mismatch"
                )
                # Check use of the constant-time primitive without timing assertions.
                with patch(
                    "evaltrace.replayer.hmac.compare_digest", wraps=hmac.compare_digest
                ) as compare:
                    with pytest.raises(CassetteMismatchError, match=reason) as caught:
                        await invoke(supplied)
                assert live == []
                assert digest
                secrets = [
                    key,
                    wrong_key,
                    *credentials.values(),
                    *supplied.values(),
                    digest,
                ]
                if missing:
                    compare.assert_not_called()
                else:
                    compare.assert_called_once()
                    expected, actual = compare.call_args.args
                    assert expected == digest and actual != digest and len(actual) == 64
                    secrets.append(actual)
                assert all(value not in str(caught.value) for value in secrets)
                if case in ("changed-password", "changed-api-key"):
                    # A failed check must leave the original event available.
                    assert await invoke(credentials) == "saved"
        assert live == []

    asyncio.run(exercise())


def test_fingerprint_mismatch_without_recording_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evaltrace.policy import Policy

    path = tmp_path / "custom.json"
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", "test-key")

    @trace
    def read(value: str) -> str:
        return "saved"

    with record(path, policy=Policy(custom_redaction_patterns=["internal-[0-9]+"])):
        read("internal-123")
    with (
        pytest.raises(CassetteMismatchError, match="end of replay"),
        replay(path, policy=Policy()),
    ):
        with pytest.raises(CassetteMismatchError) as caught:
            read("internal-123")
        assert "internal-123" not in str(caught.value)


def test_fuzzy_verifies_masked_values_before_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", "test-key")
    path = tmp_path / "filtered.json"

    @trace
    def lookup(request_id: str) -> int:
        return 42

    with record(path):
        lookup("sk-first")
        lookup("sk-second")
    with replay(path, mode="fuzzy"):
        # Neither a missing digest nor a later matching digest may bypass the first.
        for value in ("unmasked", "sk-second"):
            with pytest.raises(CassetteMismatchError, match="fingerprint mismatch"):
                lookup(value)
        assert lookup("sk-first") == lookup("sk-second") == 42


def test_fingerprint_of_wrapped_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", "test-only")
    path = tmp_path / "wrapped.json"

    @trace
    def authenticate(password: SecretStr) -> bool:
        return True

    with record(path):
        authenticate(SecretStr("private-value"))
    assert "private-value" not in path.read_text()
    with replay(path):
        with pytest.raises(CassetteMismatchError, match="fingerprint"):
            authenticate(SecretStr("different-value"))
        assert authenticate(SecretStr("private-value"))


@pytest.mark.parametrize(
    "key", [None, "", "   ", "\t\u2003", "invalid-key", "valid-key", " valid-key "]
)
def test_fuzzy_reordered_fingerprints_and_legacy_event(
    key: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evaltrace.policy import Policy

    env = "EVALTRACE_FINGERPRINT_KEY"
    original = " valid-key "
    path = tmp_path / "reordered.json"
    policy = Policy(ignore_fields=["args.context.nonce"])
    live = []

    @trace
    def lookup(city: str, context: dict[str, str]) -> str:
        live.append(city)
        return city.upper()

    def context(token: str, stamp: str) -> dict[str, str]:
        return {"token": token, "nonce": stamp, "timestamp": stamp}

    monkeypatch.setenv(env, original)
    with record(path, policy=policy) as cassette:
        lookup("public", {})
        lookup("first", context("credential-a", "old"))
        lookup("second", context("credential-b", "old"))
    live.clear()
    public, first, second = cassette.events
    assert public.args_fingerprint is None
    assert first.args_fingerprint and second.args_fingerprint
    if key is None:
        monkeypatch.delenv(env)
    else:
        monkeypatch.setenv(env, key)

    on_exit = (
        nullcontext()
        if key == original
        else pytest.raises(CassetteMismatchError, match="end of replay")
    )
    with on_exit, replay(path, mode="fuzzy", policy=policy):
        if key == original:
            with pytest.raises(CassetteMismatchError, match="fingerprint mismatch"):
                lookup("second", context("credential-a", "new"))
            assert lookup("second", context("credential-b", "new")) == "SECOND"
            assert lookup("first", context("credential-a", "new")) == "FIRST"
        else:
            reason = (
                "fingerprint mismatch"
                if key and key.strip()
                else "fingerprint key is required"
            )
            for city, token in (("second", "credential-b"), ("first", "credential-a")):
                with pytest.raises(CassetteMismatchError, match=reason) as caught:
                    lookup(city, context(token, "new"))
                assert all(
                    value not in str(caught.value)
                    for value in (
                        original,
                        "invalid-key",
                        token,
                        first.args_fingerprint,
                        second.args_fingerprint,
                    )
                )
        assert lookup("public", {}) == "PUBLIC"
    assert live == []


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_fingerprint_diagnostics_omit_untrusted_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from evaltrace.schema import save_json

    key = "opaque-recording-key"
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", key)
    path = tmp_path / "mixed.json"

    @trace
    def read(value: str, password: str = "") -> str:
        return "saved"

    with record(path) as cassette:
        read("public")
        read("protected", "private-value")
    legacy, protected = cassette.events
    digest = protected.args_fingerprint
    assert digest and legacy.args_fingerprint is None
    # Imported or unexpected calls can contain secrets under innocuous names.
    legacy.args["value"] = digest
    save_json(cassette, path)
    with replay(path, mode):
        with pytest.raises(CassetteMismatchError) as mismatch:
            read(key)
        read(digest)
        read("protected", "private-value")
        with pytest.raises(CassetteMismatchError, match="end of cassette") as extra:
            read(key + digest)
    monkeypatch.delenv("EVALTRACE_FINGERPRINT_KEY")
    with pytest.raises(CassetteMismatchError, match="end of replay") as unfinished:
        with replay(path, mode):
            pass
    for failure in (mismatch, extra, unfinished):
        assert all(
            value not in str(failure.value) for value in (key, digest, "private-value")
        )


@pytest.mark.parametrize("mode", ["strict", "fuzzy"])
def test_retry_does_not_excuse_missing_calls(tmp_path: Path, mode: str) -> None:
    @trace
    def read(index: int) -> int:
        return index

    path = tmp_path / "retry.json"
    with record(path):
        read(1)
        read(2)
    with (
        pytest.raises(CassetteMismatchError, match="end of replay"),
        replay(path, mode),
    ):
        with pytest.raises(CassetteMismatchError):
            read(0)
        assert read(1) == 1


def test_nested_traced_tools_record_replayable_boundaries(tmp_path: Path) -> None:
    calls = []

    @trace
    def inner(x: int) -> int:
        calls.append(x)
        return x + 1

    @trace
    def outer(x: int) -> int:
        return inner(x) * 2

    @trace
    async def async_outer(x: int) -> int:
        return outer(x)

    async def exercise() -> None:
        path = tmp_path / "nested.json"
        with record(path) as cassette:
            assert await async_outer(1) == 4
            assert outer(2) == 6
            assert inner(3) == 4
        assert [e.tool_name for e in cassette.events] == [
            "async_outer",
            "outer",
            "inner",
        ]
        with replay(path):
            assert await async_outer(1) == 4
            assert outer(2) == 6
            assert inner(3) == 4

    asyncio.run(exercise())
    assert calls == [1, 2, 3]
