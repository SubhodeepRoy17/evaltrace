"""Best-effort update notices for the interactive workspace only."""

import json
import os
import time
from pathlib import Path
from urllib.request import urlopen

from packaging.version import Version

from .schema import _replace_file

_PYPI = "https://pypi.org/pypi/evaltrace/json"
_DAY = 24 * 60 * 60


def disabled() -> bool:
    return bool(os.environ.get("CI")) or os.getenv("EVALTRACE_NO_UPDATE_CHECK") == "1"


def _cache_path() -> Path:
    root = os.getenv("XDG_CACHE_HOME") or os.getenv("LOCALAPPDATA")
    return (Path(root) if root else Path.home() / ".cache") / "evaltrace" / "version"


def latest(*, refresh: bool = False) -> Version | None:
    """Return the current stable PyPI version, tolerating offline/read-only hosts."""
    if disabled():
        return None
    cached = None
    try:
        cached = _cache_path()
        if not refresh and 0 <= time.time() - cached.stat().st_mtime < _DAY:
            version = Version(cached.read_text(encoding="utf-8"))
            if not version.is_prerelease:
                return version
    except (OSError, RuntimeError, ValueError):
        pass
    try:
        with urlopen(_PYPI, timeout=3) as response:
            version = Version(json.load(response)["info"]["version"])
        if version.is_prerelease:
            return None
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if cached is not None:
        try:
            _replace_file(cached, str(version))
        except OSError:
            pass
    return version
