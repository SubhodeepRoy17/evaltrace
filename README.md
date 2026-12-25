<div align="center">

# EvalTrace

**Deterministic replay and regression firewall for tool-calling AI agents**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![License MIT](https://img.shields.io/badge/License-MIT-14866D?style=flat-square)](LICENSE)
[![CI status placeholder](https://img.shields.io/badge/CI-placeholder-64748B?style=flat-square)](https://github.com/SubhodeepRoy17/evaltrace/actions/workflows/ci.yml)
![PyPI placeholder](https://img.shields.io/badge/PyPI-placeholder-64748B?style=flat-square)

[Quickstart](#60-second-quickstart) · [MCP proxy](#zero-code-mcp-proxy) · [pytest](#native-pytest-plugin) · [Policy](#regression-policy) · [GitHub Actions](#github-actions)

</div>

## Why EvalTrace?

Your booking agent used to look up a room once. After a prompt change, it retries the same lookup three times and calls a payment tool. EvalTrace shows which calls changed and can fail the pull request even if the agent still returns the expected answer.

| Task | Live API Testing | EvalTrace |
| --- | --- | --- |
| Reproduce a failure | Recreate the original service state | Replay saved tool results and errors |
| Repeat a test | Spend quota and repeat side effects | Skip the recorded tool bodies |
| Review a prompt change | Inspect two runs by hand | Compare tool order, arguments, loops, cost, and latency |
| Enforce a budget | Check usage after the run | Fail CI when recorded cost exceeds your threshold |

A **cassette** is a JSON file containing an ordered list of tool calls and run metadata. **Replay** checks an agent against one cassette. **Diff** compares two independently recorded runs.

```text
           +-----------------------------+
Agent <--> |          EvalTrace          | <--> Cassette JSON
           | Record / Replay / MCP Proxy |          |
           +-----------------------------+          | baseline + candidate
                                                    v
                                               Diff Engine
                                                    |
                                                    v
                                             GitHub PR Gate
```

## 60-second quickstart

### 1. Install from source

Use Python 3.11+ and a Bash shell. The `dev` extra includes pytest for the examples below.

```bash
git clone https://github.com/SubhodeepRoy17/evaltrace.git
cd evaltrace
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

### 2. Record a call and replay it offline

Run this from the repository root. The tool prints **once** across two calls. No API key is required.

```bash
python - <<'PY'
from evaltrace.recorder import record, trace
from evaltrace.replayer import replay

@trace
def find_room(city: str) -> dict[str, str]:
    print(f"Looking up rooms in {city}")
    return {"room": "B12"}

with record("cassettes/booking.json", metadata={"model": "mock"}):
    original = find_room("Lisbon")

with replay("cassettes/booking.json"):
    assert find_room(city="Lisbon") == original
PY
```

`@trace` works with sync and async functions. Use JSON-compatible values and wrap every external call you want to skip, including model requests. Code outside traced functions still runs.

### 3. Inspect your cassette and compare two runs

```bash
evaltrace doctor cassettes/booking.json
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json
```

`doctor` validates the schema and prints event count, unique tool count, total cost, and summed tool latency. It exits **1** for unreadable files, invalid data, or suspected secrets. Potential email addresses, phone numbers, and US Social Security numbers produce warnings. Review recordings before sharing them. Pattern matching can miss sensitive data.

The sample diff passes. The city changed from Lisbon to Porto, cost rose 10%, and tool latency fell 10%. The default cost limit is 20%.

## Replay and diff

**Strict replay** is the default. It checks the tool name, bound JSON arguments, and call order. A changed, extra, or missing call raises `CassetteMismatchError`. Each event can be consumed once.

**Fuzzy replay** allows reordering and ignores `timestamp`, `uuid`, and `request_id` at any depth. To replace those defaults, pass your own set of volatile keys.

```python
from examples.simple_agent import find_room
from evaltrace.replayer import replay

with replay("cassettes/booking.json", mode="fuzzy", volatile_keys={"nonce"}):
    find_room("Lisbon")
```

**Diff** matches identical calls first, then pairs remaining calls by tool name in order. It reports argument changes, reordering, and latency changes without failing on those differences alone. It does not grade the contents of tool results.

```bash
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json \
  --policy evaltrace.yaml --format html --output report.html
```

Choose `terminal` (default), `markdown`, or `html`. Omit `--output` to print to stdout. The self-contained HTML report includes both call timelines and expandable argument diffs. The CLI writes the report even on a policy failure.

| `evaltrace diff` exit code | Meaning |
| --- | --- |
| `0` | Policy passed |
| `1` | Policy failed |
| `2` | Invalid input, usage error, or report write failure |

<details>
<summary>Python API and cassette fields</summary>

```python
from evaltrace.diff import diff_cassettes, load_policy
from evaltrace.formatters import format_github_markdown, format_html, format_terminal
from evaltrace.schema import load_json, save_json

baseline = load_json("examples/cassettes/baseline.json")
candidate = load_json("examples/cassettes/candidate.json")
report = diff_cassettes(baseline, candidate, policy=load_policy("evaltrace.yaml"))
print(format_terminal(report))
```

- `record(path, metadata=None)` yields a `Cassette` and saves it on exit. `replay(path, mode="strict", *, volatile_keys=...)` loads it for playback.
- `load_json(path)` and `save_json(cassette, path)` read and write version `"1.0"` cassettes. The top-level fields are `version`, `metadata`, and `events`.
- Metadata accepts `model`, `prompt_hash`, `timestamp`, `total_tokens`, and `total_cost_usd`. Supply usage and cost yourself. Both default to zero.
- Each event has `id`, `tool_name`, `args`, `result`, `error`, `latency_ms`, and `timestamp`. Replay restores supported built-in exceptions and uses `RuntimeError` for unknown types.
- `diff_cassettes(baseline, candidate, policy=None)` returns a `DiffReport`. Pass `load_policy()` to read `evaltrace.yaml` explicitly in Python. All three formatters accept a report and return a string.

</details>

## Zero-code MCP proxy

For a stdio server normally launched as `python server.py`, set your MCP client's server command to the first line. End the recording session, then switch to the second line.

```bash
evaltrace proxy --record cassettes/mcp.json -- python server.py
evaltrace proxy --replay cassettes/mcp.json -- python server.py
```

Keep the `--` before the server command. Both modes launch the server and forward initialization, tool discovery, and notifications. Replay answers `tools/call` locally in recorded order. A mismatch returns a JSON-RPC error without forwarding the request. Omit both flags for plain forwarding.

## Native pytest plugin

The installed package registers a pytest plugin automatically. Save this as `tests/test_booking.py`.

```python
from evaltrace.recorder import trace

@trace
def lookup(city: str) -> str:
    return f"{city}/B12"

def test_booking(evaltrace_cassette):
    assert lookup("Lisbon") == "Lisbon/B12"
```

```bash
pytest tests/test_booking.py --evaltrace-mode=record
pytest tests/test_booking.py --evaltrace-mode=replay
```

The fixture yields a `Path`. Recording replaces `tests/cassettes/test_booking.json`. Replay is strict and fails if the cassette is missing. Use unique test names across modules because they share the same cassette directory. The default `--evaltrace-mode=off` runs tools normally. Tests that omit the fixture are unaffected.

## Regression policy

Run `evaltrace init` in a new project to create `evaltrace.yaml`. It refuses to overwrite an existing file. The CLI uses the current directory's policy when present, otherwise the defaults below. Use `--policy PATH` to select another file.

```yaml
fail_on_new_tool: true
fail_on_missing_tool: true
max_cost_increase_pct: 20.0
max_loops: 2
```

| Field | When the candidate fails |
| --- | --- |
| `fail_on_new_tool` | A tool name appears for the first time and this check is enabled. |
| `fail_on_missing_tool` | A baseline tool name disappears entirely and this check is enabled. |
| `max_cost_increase_pct` | Total cost grows by more than the limit. Any positive cost above a zero baseline fails. |
| `max_loops` | The same tool and arguments occur more than this many times, even with intervening calls. The default allows two and fails on the third. |

## GitHub Actions

Save as `.github/workflows/evaltrace.yml`. This workflow compares the checked-in examples. For your agent, point `baseline` at a reviewed recording and generate `candidate` in a preceding step. The action compares existing files.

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
      - uses: SubhodeepRoy17/evaltrace@7702539a193a5693f83b41120b740e40505156f9
        id: evaltrace
        with:
          baseline: examples/cassettes/baseline.json
          candidate: examples/cassettes/candidate.json
          policy: evaltrace.yaml
          github_token: ${{ github.event.pull_request.head.repo.full_name == github.repository && github.token || '' }}
```

The [composite action](action.yml) writes Markdown to the job summary and exposes the report path as `steps.evaltrace.outputs.report`. With a writable `github_token` input or `GITHUB_TOKEN` environment variable, it creates or updates a PR comment before enforcing the policy. The snippet skips comments on fork PRs. Make the `compare` check required to block merges on failure.

### Example PR comment

Generated with `--format markdown` from the [baseline](examples/cassettes/baseline.json) and [candidate](examples/cassettes/candidate.json).

> ## Evaltrace — PASS
>
> | Added | Removed | Reordered | Argument diffs | Loops | Cost | Latency |
> | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
> | 0 | 0 | 0 | 1 | 0 | +10.00% | -10.00% |
>
> <details><summary>Argument diffs (1)</summary>
>
> ```text
> find_room #1 /city  "Lisbon" -> "Porto"
> ```
>
> </details>

## Roadmap

These ideas are open for discussion.

- Add cassette migration tools for future schema versions.
- Support project-specific redaction patterns.
- Compare multiple scenarios in one CI report.

## Contributing

Start with the [development conventions](AGENTS.md). The package lives in [src/evaltrace](src/evaltrace), with [examples](examples) and [tests](tests) alongside it. Use strict Pydantic v2 models and keep replay tests independent of live services, clocks, and unseeded randomness.

```bash
python -m pip install -e '.[dev]'
pytest
```

Include a regression test and the test results in your pull request.

---

**EvalTrace** · [MIT License](LICENSE) · Copyright © 2026 Subhodeep Roy
