"""Independent, deterministic traces for CLI and formatter tests."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from evaltrace.schema import Cassette, CassetteMetadata, ToolCallEvent, save_json


def _write_trace(
    path: Path, value: str, cost: float, latency: float, count: int = 1
) -> str:
    timestamp = datetime(2025, 1, 1, tzinfo=UTC)
    cassette = Cassette(
        metadata=CassetteMetadata(timestamp=timestamp, total_cost_usd=cost),
        events=[
            ToolCallEvent(
                id=str(i),
                tool_name="read_index",
                args={"partition": value},
                result={"data": ["payload-42"]},
                timestamp=timestamp,
                latency_ms=latency,
            )
            for i in range(1, count + 1)
        ],
    )
    save_json(cassette, path)
    return str(path)


@pytest.fixture
def baseline(tmp_path: Path) -> str:
    return _write_trace(tmp_path / "before.json", "alpha", 0.01, 100)


@pytest.fixture
def candidate(tmp_path: Path) -> str:
    return _write_trace(tmp_path / "after.json", "beta", 0.011, 90)


@pytest.fixture
def repeated(tmp_path: Path) -> str:
    return _write_trace(tmp_path / "repeated.json", "gamma", 0.01, 100, 3)


@pytest.fixture
def imported_traces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, list[str]]:
    """Real JSONL imports intentionally bypass the recorder's masking."""
    import json
    from evaltrace.adapters import import_jsonl

    monkeypatch.chdir(tmp_path)
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['tenant-[0-9]+']\n")
    log = tmp_path / "external.jsonl"
    left, right = [tmp_path / side / "tenant-123.json" for side in ("old", "new")]
    for path, password in [(left, "oldPass"), (right, "newPass")]:
        row = {
            "tool_name": "lookup",
            "args": {"users": [{"password": {"value": password}}]},
        }
        extra = {
            "tool_name": "sk-hiddenTool" if path == left else "tenant-456",
            "args": {"nested": [{"password": "nestedPass", "note": "Bearer rawToken"}]},
            "result": [{"api_key": "fieldKey", "contact": "person@example.org"}],
            "metadata": {"sk-keyName": "sk-insideMeta"},
        }
        rows = [row, *([extra] * 3)]
        rows[0]["_evaltrace"] = {"model": "sk-modelName"}
        log.write_text("".join(json.dumps(item) + "\n" for item in rows))
        save_json(import_jsonl(log), path)
    secrets = [
        "oldPass",
        "newPass",
        "nestedPass",
        "rawToken",
        "fieldKey",
        "person@example.org",
        "sk-hiddenTool",
        "tenant-123",
        "tenant-456",
        "sk-keyName",
        "sk-insideMeta",
        "sk-modelName",
    ]
    return left, right, secrets
