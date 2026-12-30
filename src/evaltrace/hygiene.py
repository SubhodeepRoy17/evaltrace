"""Plan cassette maintenance without writing during discovery or validation."""

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote

from .diff import diff_cassettes
from .policy import Policy
from .schema import Cassette, _replace_file
from .suite import _files


@dataclass(frozen=True)
class Update:
    source: Path
    target: Path
    before: bytes | None
    after: bytes
    changed: bool
    failed: bool


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular file")
    return path.read_bytes()


def _baseline(path: Path) -> bytes | None:
    if path.is_symlink():
        raise ValueError("Unsafe destination")
    if not path.exists():
        return None
    if path.stat().st_nlink > 1:
        raise ValueError("Shared baseline file")
    return _read(path)


def plan_updates(baseline: Path, candidate: Path, policy: Policy) -> list[Update]:
    """Grade matched files with the suite policy. Never remove baseline-only files."""
    if baseline.is_symlink() or (baseline.exists() and not baseline.is_dir()):
        raise ValueError("Invalid baseline directory")
    if baseline.resolve() == candidate.resolve():
        raise ValueError("Identical directories")
    updates = []
    for name, source in sorted(_files(candidate).items()):
        target = baseline / name
        before = _baseline(target)
        after = _read(source)
        new = Cassette.model_validate_json(after)
        failed = False
        changed = True
        if before is not None:
            old = Cassette.model_validate_json(before)
            failed = not diff_cassettes(old, new, policy).passed
            # Ignore serialization whitespace and key ordering, but include metadata
            # and fields that policy deliberately ignores during grading.
            changed = before != after and json.dumps(
                json.loads(before), sort_keys=True
            ) != json.dumps(json.loads(after), sort_keys=True)
        updates.append(Update(source, target, before, after, changed, failed))
    if not updates:
        raise ValueError("No candidates")
    return updates


def apply_updates(updates: list[Update]) -> None:
    """Recheck all reviewed files before the first atomic replacement."""
    for item in updates:
        if (
            item.target.parent.is_symlink()
            or _baseline(item.target) != item.before
            or _read(item.source) != item.after
        ):
            raise ValueError("Files changed during review")
    for item in updates:
        if item.changed:
            _replace_file(item.target, item.after)


def _raise(error: OSError) -> None:
    raise error


def _walk(folder: Path) -> Iterator[Path]:
    # Do not silently classify files as orphaned after a partial directory scan.
    for root, _, names in os.walk(folder, onerror=_raise):
        for name in names:
            yield Path(root, name)


def _references(tests: Path) -> str:
    sources = []
    workflows = Path(".github/workflows")
    for folder in {
        tests.resolve(),
        workflows.resolve(),
        tests.resolve().parent / workflows,
    }:
        if not folder.exists():
            continue
        if not folder.is_dir():
            raise ValueError("Invalid reference directory")
        for path in _walk(folder):
            if path.suffix.lower() in {
                ".py",
                ".pyi",
                ".js",
                ".jsx",
                ".ts",
                ".tsx",
                ".sh",
                ".yaml",
                ".yml",
                ".toml",
                ".ini",
                ".txt",
                ".feature",
            }:
                sources.append(path.read_text(encoding="utf-8"))
    return "\n".join(sources).replace("\\", "/").casefold()


def _suite_references(text: str) -> set[str]:
    """Recognize directory arguments in workflow steps and action inputs."""
    folders = set()
    for line in text.splitlines():
        match = re.search(
            r"""\b(?:baseline_dir|candidate_dir)\s*:\s*["']?([^\s"']+)""", line
        )
        if match:
            folders.add(match[1].rstrip("/"))
        command = re.search(r"\bevaltrace\s+(?:run|update-baseline)\s+(.+)", line)
        if command:
            folders.update(
                arg.strip("\"'").rstrip("/") for arg in command[1].split()[:2]
            )
    return folders


def _referenced(path: Path, refs: str, folders: set[str], globs: set[str]) -> bool:
    if re.search(
        r"(?<![\w.-])" + re.escape(path.name.casefold()) + r"(?![\w.-])", refs
    ):
        return True
    absolute = path.resolve().as_posix().casefold()
    parent = absolute.rsplit("/", 1)[0]
    if any(
        parent == folder or parent.endswith("/" + folder.removeprefix("./"))
        for folder in folders
    ):
        return True
    if any(
        fnmatchcase(absolute, "*/" + glob.removeprefix("./"))
        or fnmatchcase(absolute, glob)
        for glob in globs
    ):
        return True
    # pytest derives scoped and parametrized cassette names from node names.
    test_name = unquote(path.stem).partition("[")[0].casefold()
    return test_name.startswith("test") and bool(
        re.search(r"\bdef\s+" + re.escape(test_name) + r"\s*\(", refs)
    )


def orphan_candidates(directory: Path, tests: Path) -> dict[Path, bytes]:
    """Conservative static search. Dynamic references still require human review."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Invalid cassette directory")
    refs = _references(tests)
    folders = _suite_references(refs)
    globs = {
        word
        for word in re.findall(r"""[^\s"'()]+\.json""", refs)
        if "*" in word or "?" in word
    }
    result = {}
    for path in _walk(directory):
        if (
            path.suffix != ".json"
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_nlink > 1
        ):
            continue
        if _referenced(path, refs, folders, globs):
            continue
        data = _read(path)
        try:
            payload = json.loads(data)
            if not isinstance(payload, dict) or "events" not in payload:
                continue
            Cassette.model_validate_json(data)
        except ValueError:
            continue
        result[path] = sha256(data).digest()
    return result
