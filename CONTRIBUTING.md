# Contributing to EvalTrace

Welcome! A small reproduction, a clearer example, or a test for an unexpected
tool call can make EvalTrace more useful. If you're looking for a place to start,
browse [good first issues](https://github.com/SubhodeepRoy17/evaltrace/labels/good%20first%20issue).

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md). For a possible
credential leak or proxy vulnerability, use the [private reporting process](SECURITY.md).

## Set up a local checkout

Fork the repository, clone your fork, and open a Bash shell at the repository root.
On Windows, run the commands inside an Ubuntu WSL terminal. Keeping the checkout
under your Linux home directory can speed up package installation and tests.

Use Python 3.11 or newer. On Ubuntu, install the matching Python venv package
if your interpreter cannot create a virtual environment.

```bash
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
evaltrace --no-banner --help
```

Activate the environment again in each new shell. The editable install picks up
changes under [src/evaltrace](src/evaltrace). Repeat the install after changing
dependencies or plugin entry points.

## Verify a change

```bash
pytest
evaltrace doctor examples/cassettes/baseline.json
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json --policy evaltrace.yaml
```

The sample comparison should pass. To see a policy failure, replace
`candidate.json` with `regression.json`. Three identical calls exceed the
default limit of two, so the command exits 1.

Run `evaltrace doctor` on each cassette you add or edit. It checks the schema
and scans for common credentials and personal information. Review warnings
manually, including when the command exits 0. Use synthetic data in examples
and tests. Never commit production cassettes or live credentials.

## Code conventions

- Target Python 3.11+. Annotate functions and use built-in generics such as
  `list[str]` and unions such as `str | None`.
- Define strict Pydantic v2 models with `ConfigDict(strict=True, extra="forbid")`.
  Use `model_validate()` and `model_dump()` at data boundaries.
- Keep replay deterministic. Use local fixtures, fixed inputs, and mock servers.
  Avoid live APIs, wall-clock dependencies, and unseeded randomness in tests.
- Keep JSON-RPC stdout clean. Send proxy diagnostics to stderr.

See [AGENTS.md](AGENTS.md) for module responsibilities.

## Extend the comparison pipeline

### Add a matcher

1. Start with a failing test that shows which calls should match and which must
   remain distinct. Include repeated calls and a changed argument.
2. For replay, inspect `_canonical`, `_Replayer.call`, and `replay` in
   [replayer.py](src/evaltrace/replayer.py). Preserve strict matching by default,
   consume each match once, and never fall back to a live tool on mismatch.
3. For baseline comparisons, change `_match` in [diff.py](src/evaltrace/diff.py).
   It maps candidate indices to baseline indices. Test insertions, duplicates,
   and reordering so an added call does not shift every later match.
4. Run `pytest tests/test_replayer.py tests/test_diff.py`. MCP replay has its
   own matching path in [mcp_proxy.py](src/evaltrace/mcp_proxy.py). If the
   change also applies there, cover it in `tests/test_mcp_proxy.py`.

### Add a formatter

1. Write a function accepting a `DiffReport` and returning a string in
   [formatters.py](src/evaltrace/formatters.py). Keep policy decisions in
   `diff.py` and escape cassette text for the target format.
2. Add the name to `OutputFormat` and the renderer mapping in
   [cli.py](src/evaltrace/cli.py). Keep stdout and `--output` consistent.
3. Test passing and failing reports, empty runs, and special characters.
   Run `pytest tests/test_formatters.py tests/test_cli.py tests/test_banner.py`.
   Update the [README](README.md) with a working example.

## Send a pull request

Keep the change focused and include a regression test for behavior changes.
Use a Conventional Commit subject of the form `type: short description`.

| Type | Example |
| --- | --- |
| `feat` | `feat: add a cassette comparison format` |
| `fix` | `fix: preserve duplicate call order during replay` |
| `docs` | `docs: explain fuzzy replay matching` |
| `chore` | `chore: refresh development dependencies` |
| `test` | `test: cover empty cassette comparisons` |

Before submitting, run the full `pytest` suite and `git diff --check`.
Explain what changed, link the relevant issue, and share the checks you ran
and any failures. Leave unrelated cleanup for a separate pull request.
