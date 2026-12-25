"""Opt-in cassette recording and replay for pytest."""

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("evaltrace").addoption(
        "--evaltrace-mode",
        choices=("record", "replay", "off"),
        default="off",
        help="Record or replay traced calls in tests requesting evaltrace_cassette (default: off).",
    )


@pytest.fixture
def evaltrace_cassette(request: pytest.FixtureRequest) -> Iterator[Path]:
    """Yield the test's cassette path and apply the selected mode for its lifetime."""
    # Parameter IDs may contain separators. Keep each test name in a single file.
    name = quote(request.node.name, safe="[]")
    path = request.config.rootpath / "tests" / "cassettes" / f"{name}.json"
    mode = request.config.getoption("evaltrace_mode")
    if mode == "off":
        yield path
        return

    from .recorder import record
    from .replayer import replay

    with record(path) if mode == "record" else replay(path):
        yield path
