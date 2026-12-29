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
    folder = request.config.rootpath / "tests" / "cassettes"
    # Use the parent node ID even when pytest selects a single test. Collection
    # order and the presence of siblings must never change a recording path.
    scope = quote(request.node.parent.nodeid, safe="[]")
    path = folder / scope / f"{name}.json"
    mode = request.config.getoption("evaltrace_mode")
    legacy = folder / f"{name}.json"
    if mode == "replay" and not path.exists() and legacy.is_file():
        matches = [
            item for item in request.session.items if item.name == request.node.name
        ]
        if len(matches) > 1:
            pytest.fail("Ambiguous legacy cassette. Re-record the same-named tests.")
        path = legacy
    if mode == "off":
        yield path
        return

    from .recorder import record
    from .replayer import replay

    with record(path) if mode == "record" else replay(path):
        yield path
