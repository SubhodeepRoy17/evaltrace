"""Run from an editable install with python benchmarks/bench_evaltrace.py.

Each op represents one input call. Record includes saving, replay includes loading.
Diff compares one changed result per event. JSON measures safe report serialization.
Compare runs on the same machine and Python version with tracemalloc enabled.
"""

import argparse
import gc
import json
import math
import os
import platform
import sys
import tracemalloc
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import Iterator

from evaltrace.diff import Policy, diff_cassettes
from evaltrace.formatters import format_json
from evaltrace.recorder import record, trace
from evaltrace.replayer import replay
from evaltrace.schema import load_json


def lookup(index: int, password: str) -> str:
    return f"item-{index}"


traced = trace(lookup)


def exercise(tool: Callable[[int, str], str], size: int) -> None:
    for index in range(size):
        if tool(index, "fake-input-secret") != f"item-{index}":
            raise RuntimeError("Unexpected tool result")


@contextmanager
def measure(times: dict[str, float], stage: str, size: int) -> Iterator[None]:
    gc.collect()
    tracemalloc.start()
    try:
        start = perf_counter_ns()
        yield
        ms = (perf_counter_ns() - start) / 1e6
        peak = tracemalloc.get_traced_memory()[1] / 2**20
    finally:
        tracemalloc.stop()
    times[stage] = ms
    print(
        f"{size:>6,}  {stage:<12} {size * 1000 / ms:>12,.0f} {ms:>12,.2f} {peak:>10.2f}"
    )


def benchmark(size: int, path: Path) -> dict[str, float]:
    policy = Policy(fail_on_result_change=True)
    times: dict[str, float] = {}
    with measure(times, "bare", size):
        exercise(lookup, size)
    with measure(times, "record", size):
        with record(path, policy=policy) as baseline:
            exercise(traced, size)
    with measure(times, "replay", size):
        with replay(path, policy=policy):
            exercise(traced, size)

    candidate = load_json(path)
    for event in candidate.events:
        event.result = "Bearer fake-output-secret"
    with measure(times, "diff", size):
        report = diff_cassettes(baseline, candidate, policy)
    with measure(times, "redacted JSON", size):
        output = format_json(report)
    if (
        report.passed
        or len(json.loads(output)["result_diffs"]) != size
        or "fake-output-secret" in output
        or "[REDACTED]" not in output
        or "fake-input-secret" in path.read_text(encoding="utf-8")
    ):
        raise RuntimeError("Unexpected diff or redaction failure")
    overhead = (times["record"] - times["bare"]) * 1000 / size
    print(f"        Record overhead vs bare: {overhead:.2f} us/call\n")
    return times


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[100, 1000, 5000])
    parser.add_argument(
        "--max-ms-per-1000",
        type=float,
        metavar="MS",
        help="Exit 1 if any EvalTrace stage exceeds this time per 1,000 calls (default unlimited).",
    )
    args = parser.parse_args()
    limit = args.max_ms_per_1000
    if any(size <= 0 for size in args.sizes):
        parser.error("sizes must be positive")
    if limit is not None and (not math.isfinite(limit) or limit <= 0):
        parser.error("budget must be a positive finite number")

    os.environ.pop("EVALTRACE_FINGERPRINT_KEY", None)
    print(
        f"Python {platform.python_version()} | {platform.system()} {platform.machine()} | tracemalloc"
    )
    print(
        f"{'Calls':>6}  {'Stage':<12} {'Ops/sec':>12} {'Elapsed ms':>12} {'Peak MiB':>10}"
    )
    failed = False
    with TemporaryDirectory() as directory:
        for size in args.sizes:
            times = benchmark(size, Path(directory) / f"{size}.json")
            for stage, ms in times.items():
                normalized = ms * 1000 / size
                if stage != "bare" and limit is not None and normalized > limit:
                    print(
                        f"{size} calls, {stage}: {normalized:.2f} exceeds budget of {limit:g} ms/1000",
                        file=sys.stderr,
                    )
                    failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
