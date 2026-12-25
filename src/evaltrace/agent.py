"""Run a user-selected Python entry point in the current trace context."""

import runpy
import sys
from pathlib import Path


def run_script(script: Path, arguments: list[str]) -> None:
    """Match Python script imports and argv, including arguments after --."""
    argv, search_path = sys.argv, sys.path
    sys.argv = [str(script), *arguments]
    sys.path = [str(script.resolve().parent), *search_path]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        # A successful sys.exit must still check for unused replay events.
        if exc.code not in (None, 0):
            raise
    finally:
        sys.argv, sys.path = argv, search_path
