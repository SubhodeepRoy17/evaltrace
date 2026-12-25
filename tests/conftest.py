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
