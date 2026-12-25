# EvalTrace

**The VCR/Playwright for tool-calling AI agents**

Record tool calls in a JSON cassette, replay them offline, and fail CI when an agent starts using unexpected tools, repeats calls, or exceeds a cost threshold.

## Quickstart

### Install

Use Python 3.11+ in a virtual environment. From the repository root, run

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
evaltrace --help
```

### Record once, replay offline

Save this as `demo.py` and run `python demo.py`. The tool prints once, even though the agent calls it twice.

```python
from evaltrace.recorder import record, trace
from evaltrace.replayer import replay


@trace
def find_room(city: str) -> str:
    print(f"Running lookup for {city}")
    return "B12"


with record("cassettes/booking.json", metadata={"model": "mock"}):
    room = find_room("Lisbon")

with replay("cassettes/booking.json"):
    assert find_room(city="Lisbon") == room
```

`@trace` supports sync and async tools. Replay skips their bodies. Wrap every external call you need to run offline, including model calls. Use JSON-compatible inputs and outputs.

- **Strict** replay checks tool names, arguments, and call order. A changed, extra, or missing call raises `CassetteMismatchError`.
- **Fuzzy** replay with `replay(path, mode="fuzzy")` allows reordering and ignores `timestamp`, `uuid`, and `request_id` at any depth. Pass `volatile_keys={"nonce"}` to replace that set.

Recording masks common credentials. Review cassettes before committing them or sharing reports, especially when tools return personal data.

### Diff in CI

Try the checked-in pair, then substitute a reviewed baseline and a fresh recording from your agent.

```bash
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json \
  --policy evaltrace.yaml --format terminal
```

The sample passes with one argument change, 10% higher cost, and 10% lower total tool latency. Use `--format markdown` for a PR-ready report. Exit codes are **0** for pass, **1** for policy failure, and **2** for invalid inputs.

## pytest integration

Install with `python -m pip install -e '.[dev]'` to register the plugin. Request the
`evaltrace_cassette` fixture in tests that call `@trace` tools. It yields a
`Path` under the pytest project root. For example, `test_booking` uses
`tests/cassettes/test_booking.json`. Use unique test names across modules.

```bash
pytest --evaltrace-mode=record
pytest --evaltrace-mode=replay
```

Recording replaces the test's cassette. Replay uses strict matching and fails
if the file is missing. The default `--evaltrace-mode=off` runs tools normally.
Tests without the fixture are unaffected.

## Zero-code MCP proxy

In your MCP client's stdio configuration, prefix the existing server command with EvalTrace. For a server normally started with `python server.py`, use the first command to record a session. After the session ends, switch to the second command to replay it.

```bash
evaltrace proxy --record cassettes/mcp.json -- python server.py
evaltrace proxy --replay cassettes/mcp.json -- python server.py
```

Keep the `--` before the server command. Both modes start the server and forward initialization, tool discovery, and notifications. Replay answers `tools/call` requests locally in recorded order. A mismatch returns a JSON-RPC error without invoking the tool.

## Policy reference

Run `evaltrace init` in a new project to create `evaltrace.yaml`. It preserves existing files. The CLI reads this file from the current directory, uses built-in defaults if absent, or accepts an explicit `--policy PATH`.

```yaml
fail_on_new_tool: true
fail_on_missing_tool: true
max_cost_increase_pct: 20.0
max_loops: 2
```

| Setting | Failure condition |
| --- | --- |
| `fail_on_new_tool` | A tool name appears only in the candidate. |
| `fail_on_missing_tool` | A baseline tool name disappears entirely. |
| `max_cost_increase_pct` | Cost grows by more than this percentage. Any positive cost above a zero baseline fails. |
| `max_loops` | Identical calls to one tool exceed this count across the candidate, even when separated by other calls. |

Supply `total_cost_usd` in recording metadata to track cost. It defaults to zero. Argument changes, reordering, and latency changes are reported without independently failing the comparison.

## GitHub Actions

Save this as `.github/workflows/evaltrace.yml`. The example uses the sample cassettes in this repository. For your own project, update both paths and generate the candidate before the comparison step.

```yaml
name: EvalTrace
on: [pull_request]

permissions:
  contents: read
  pull-requests: write

jobs:
  compare:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: SubhodeepRoy17/evaltrace@d39a977109a27fbf5b49eea80377145a791cd765
        id: evaltrace
        with:
          baseline: examples/cassettes/baseline.json
          candidate: examples/cassettes/candidate.json
          github_token: ${{ github.event.pull_request.head.repo.full_name == github.repository && github.token || '' }}
```

The action writes Markdown to the job summary and exposes the file path as `steps.evaltrace.outputs.report`. With a writable token, it posts or updates a PR comment before enforcing the policy. The example skips comments on fork PRs. Omit `github_token` and the write permission for summary-only runs.

## Contributing

The Python package lives in `src/evaltrace/`. Tests and runnable examples live in `tests/` and `examples/`. From an activated virtual environment, install the development dependencies and run the suite.

```bash
python -m pip install -e '.[dev]'
pytest
```

Follow [AGENTS.md](AGENTS.md). Keep replay deterministic, use strict Pydantic v2 models, and add a regression test for behavior changes. Include the test results in your pull request.

## License

[MIT](LICENSE)
