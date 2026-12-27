# EvalTrace benchmarks

Run from the repository root in a virtual environment.

```bash
python -m pip install -e .
python benchmarks/bench_evaltrace.py
python benchmarks/bench_evaltrace.py --sizes 1000 5000 --max-ms-per-1000 1500
```

The default run measures 100, 1,000, and 5,000 calls. Each operation represents
one call, including in the diff and JSON rows. Recording includes writing a
temporary cassette. Replay includes loading it. Record overhead subtracts the
same loop with the undecorated tool. Every candidate result changes to a fake
Bearer token so report generation exercises redaction.

The script uses a fixed policy and disables credential fingerprinting for the
benchmark process. Peak MiB covers Python allocations traced during each stage.
Tracing adds overhead, so compare repeated runs on the same machine with the
same interpreter, dependencies, and temporary filesystem.

The optional budget applies separately to each EvalTrace stage at each size.
For example, 1,500 ms per 1,000 calls allows 7,500 ms for a 5,000-call stage.
The script prints all rows and exits 1 if any stage exceeds the budget.
