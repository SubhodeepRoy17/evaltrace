"""Exercise the benchmark CLI without imposing a machine-specific speed target."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "budget, expected", [([], 0), (["--max-ms-per-1000", "1e-9"], 1)]
)
def test_benchmark_budget(budget: list[str], expected: int, tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "benchmarks" / "bench_evaltrace.py"
    result = subprocess.run(
        [sys.executable, str(script), "--sizes", "5", *budget],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == expected, result.stderr
    for label in ("record", "replay", "diff", "redacted JSON", "Peak MiB"):
        assert label in result.stdout
    assert ("exceeds budget" in result.stderr) == bool(budget)
