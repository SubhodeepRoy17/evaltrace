<div align="center">

<table align="center"><tr><td align="left">

```text
██████ ██  ██ ▄████▄ ██     ██████ █████▄ ▄████▄ ▄█████ ██████
██     ██  ██ ██  ██ ██       ██   ██  ██ ██  ██ ██     ██
█████  ██  ██ ██████ ██       ██   █████▀ ██████ ██     █████
██     ▀█▄▄█▀ ██  ██ ██       ██   ██ ██  ██  ██ ██     ██
██████  ▀██▀  ██  ██ ██████   ██   ██  ██ ██  ██ ▀█████ ██████
```

</td></tr></table>

**Deterministic replay & regression firewall for tool-calling AI agents**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-0891B2?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![License MIT](https://img.shields.io/badge/License-MIT-E95420?style=flat-square)](LICENSE)
[![MCP Compatible](https://img.shields.io/badge/MCP-Compatible-772953?style=flat-square)](#mcp-proxy)
[![Pytest](https://img.shields.io/badge/Pytest-Plugin-0A83CD?style=flat-square&logo=pytest&logoColor=white)](#pytest-plugin)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome-16805D?style=flat-square&logo=github&logoColor=white)](CONTRIBUTING.md)

**[Quickstart](#quickstart) · [Features](#key-capabilities) · [Batch CI](#batch-ci) · [MCP Proxy](#mcp-proxy) · [Pytest Plugin](#pytest-plugin) · [Policy](#policy) · [Contributing](#contributing)**

![EvalTrace flags an invented coupon_code and three identical find_room calls, then exits with code 1](https://raw.githubusercontent.com/SubhodeepRoy17/evaltrace/main/docs/evaltrace-diff.gif)

</div>

## Quickstart

An agent can return the right answer after calling a tool three times. EvalTrace records the calls so you can reproduce the run offline and catch the extra work in CI. Try it without an API key.

### Install from source

Use Python 3.11+ in Bash. The `dev` extra includes pytest.

```bash
git clone https://github.com/SubhodeepRoy17/evaltrace.git
cd evaltrace
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Run `evaltrace` for the command menu or `evaltrace --no-banner --help` for compact help.

### Record once, replay offline

Paste this into your shell from the repository root. The first call writes a JSON **cassette** with the tool name, arguments, result, and timing. The second call reads the saved result.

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

```text
Looking up rooms in Lisbon
```

Only one lookup runs. Use `@trace` on sync or async functions with JSON-compatible inputs and outputs. Wrap each external call you want to skip, including model requests.

### Cassette Doctor

```bash
evaltrace doctor cassettes/booking.json
```

`doctor` validates one cassette and scans nested data for credentials and personal information. Your timing will vary. Here’s the output for the checked-in baseline.

```console
$ evaltrace doctor examples/cassettes/baseline.json
Events: 1
Unique tools: 1
Total cost: $0.010000
Total latency: 100.00 ms
No potential secrets or PII detected.
```

A schema error, unreadable file, invalid policy, or suspected secret exits **1**. Potential personal information alone triggers a warning. Review cassettes before sharing them, even when the scan passes.

### Compare the sample runs

```console
$ evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json
Evaltrace | PASS
0 added, 0 removed, 0 reordered, 1 argument changes, 0 loops, 0 failures
Cost +10.00%  |  Latency -10.00%

Argument diffs
  - find_room #1 /city  "Lisbon" -> "Porto"
```

**Why did this pass?** The city changed and cost rose 10%. The default policy reports argument changes and allows cost increases up to 20%. Strict replay would reject the changed city.

To reproduce the failure in the demo, run the same command with `examples/cassettes/regression.json` as the candidate. The invented coupon appears in the argument diff. The third identical lookup triggers exit **1**.

### Inspect, watch, and redact

```bash
evaltrace inspect examples/cassettes/regression.json
evaltrace inspect examples/cassettes/regression.json --full
evaltrace diff --watch examples/cassettes/baseline.json examples/cassettes/candidate.json
evaltrace redact examples/cassettes/candidate.json --output clean.json
evaltrace doctor clean.json
```

- **Inspect** scales latency bars to the slowest call and marks loops. Use `--full` to expand masked previews. The header shows run totals. A dash means the tool result lacks per-call usage data.
- **Watch** refreshes the terminal report when either file or the policy changes. Press Ctrl+C to stop.
- **Redact** prints scrubbed JSON by default. Use `--output` for a copy or `--in-place` to replace the source. Review the result before sharing it, as patterns can miss sensitive data.

All three commands read `evaltrace.yaml` when present. Watch and redact also accept `--policy path/to/policy.yaml`.

### Import, export, and merge traces

```bash
evaltrace export examples/cassettes/baseline.json --format jsonl --output calls.jsonl
evaltrace import calls.jsonl --output restored.json
evaltrace merge restored.json examples/cassettes/candidate.json --output merged.json
evaltrace export merged.json --format mermaid
```

Both export formats print to stdout when you omit `--output`. Paste the Mermaid output into a `mermaid` code fence in a PR to show tool names, status, and latency.

JSONL accepts one tool call per line. For example, this is a complete input line.

```json
{"tool_name":"find_room","args":{"city":"Lisbon"},"result":{"room":"B12"},"latency":100,"error":null}
```

Both `latency` and `latency_ms` use milliseconds. Missing IDs are numbered from 1. Missing timestamps default to the run timestamp or the Unix epoch. EvalTrace stores run metadata under `_evaltrace` on the first line, including for an empty trace. JSONL preserves raw payloads, so run `evaltrace redact` before sharing sensitive logs.

Merge follows file order, renumbers calls, and sums tokens, cost, and call latency. Overlapping calls each contribute their full latency.

## Key Capabilities

| Capability | What you can do |
| --- | --- |
| [Zero-Code Recorder](#mcp-proxy) | Capture an existing MCP server session by changing its launch command. |
| [Deterministic Replay](#replay-and-reports) | Replay saved results and errors in strict or fuzzy mode without running traced tools. |
| [Regression Firewall](#policy) | Fail a check on new or missing tools, repeated calls, or cost growth. |
| [MCP Stdio Proxy](#mcp-proxy) | Replay `tools/call` locally while forwarding setup, discovery, and notifications. |
| [HTML/Markdown/JSON Reports](#batch-ci) | Inspect an offline timeline, post a PR summary, or feed a dashboard. |
| [Native Pytest Plugin](#pytest-plugin) | Record and replay a cassette per test with one fixture. |
| [Cassette Doctor](#cassette-doctor) | Validate JSON and find possible secrets without printing their values. |
| [Batch Suite Runner](#batch-ci) | Compare directories by filename and catch missing scenarios. |

<details>
<summary>How the pieces fit together</summary>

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

</details>

### Replay and reports

**Strict replay** checks the tool name, bound JSON arguments, and call order. A changed, extra, or missing call raises `CassetteMismatchError`. Each recorded call can be consumed once.

<details>
<summary>Fuzzy replay with volatile arguments</summary>

Fuzzy mode allows reordered calls and ignores `timestamp`, `uuid`, and `request_id` at any depth. Pass `volatile_keys` to replace the default set. This example reuses the quickstart cassette and ignores a new request nonce.

```python
from evaltrace.recorder import trace
from evaltrace.replayer import replay

@trace
def find_room(city: str, nonce: str) -> dict[str, str]:
    raise AssertionError("Live lookup during replay")

with replay("cassettes/booking.json", mode="fuzzy", volatile_keys={"nonce"}):
    assert find_room("Lisbon", nonce="req-42") == {"room": "B12"}
```

</details>

<details>
<summary>HTML report preview · timelines, argument changes, and failures</summary>

```bash
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json \
  --policy evaltrace.yaml --format html --output report.html
```

Open `report.html` in a browser. The self-contained file works offline. For the sample pair, the header shows **PASS** · cost **+10.00%** · latency **−10.00%** · **0 loops**.

| Tool-call timeline | Baseline | Candidate |
| --- | --- | --- |
| Call #1 | `find_room` · 100.00 ms | `find_room` · 90.00 ms |
| Expanded `/city` argument | `"Lisbon"` | `"Porto"` |

Expand individual argument changes to inspect the JSON values. Failed reports highlight policy violations and affected calls.

</details>

<details>
<summary>Python API and cassette fields</summary>

```python
from evaltrace.diff import diff_cassettes, load_policy
from evaltrace.formatters import format_terminal
from evaltrace.schema import load_json

baseline = load_json("examples/cassettes/baseline.json")
candidate = load_json("examples/cassettes/candidate.json")
report = diff_cassettes(baseline, candidate, policy=load_policy("evaltrace.yaml"))
print(format_terminal(report))
```

- `record(path, metadata=None, *, policy=None)` yields a `Cassette` and saves it on exit. `replay(path, mode="strict", *, volatile_keys=..., policy=None)` loads it for playback.
- `load_json(path)` and `save_json(cassette, path)` read and write version `"1.0"` cassettes. The top-level fields are `version`, `metadata`, and `events`.
- Metadata accepts `model`, `prompt_hash`, `timestamp`, `total_tokens`, and `total_cost_usd`. Supply usage and cost yourself. Both default to zero.
- Each event has `id`, `tool_name`, `args`, `result`, `error`, `latency_ms`, and `timestamp`. Replay restores supported built-in exceptions and uses `RuntimeError` for unknown types.
- `diff_cassettes(baseline, candidate, policy=None)` returns a `DiffReport`. Pass `load_policy()` to read `evaltrace.yaml` explicitly in Python. All four formatters accept a report and return a string.

</details>

## Batch CI

### Compare a suite

Give each scenario the same filename in both directories. Try a passing suite with the sample booking files.

```bash
mkdir -p suite/baseline suite/candidate
cp examples/cassettes/baseline.json suite/baseline/booking.json
cp examples/cassettes/candidate.json suite/candidate/booking.json

evaltrace run suite/baseline suite/candidate --policy evaltrace.yaml
evaltrace run suite/baseline suite/candidate --format json --output suite.json
```

```text
EvalTrace suite | PASS

Total  Passed  Failed  Missing  Cost delta
-----  ------  ------  -------  ----------
1      1       0       0        +10.00%
```

`run` pairs top-level `.json` files by exact filename. Each name counts once. The cost delta compares summed costs across matched pairs, including failures. Keep JSON reports outside both directories.

| Exit | `diff` and `run` |
| --- | --- |
| `0` | All comparisons passed. |
| `1` | A policy failed or a suite file was missing on either side. |
| `2` | Invalid input, two empty directories, or a report write error. |

Both commands accept `--format terminal` (default), `markdown`, `html`, or `json`. With `--output PATH`, the CLI saves the report even on a policy failure. Otherwise it prints to stdout.

<details>
<summary>JSON for dashboards</summary>

```bash
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json --format json
```

`diff` emits a single comparison. Suite JSON contains a `passed` boolean, a `summary` with counts and costs, and filename-sorted `results`. Each result has a `report` or identifies the `missing_side`. A percentage change from zero to a positive cost is `null`, as is the suite delta when no pairs exist.

</details>

### Find expensive or repetitive tools

```console
$ evaltrace stats examples/cassettes/
Cassettes: 3
Tool calls: 5
Average latency: 98.00 ms
Total tokens: 0
Total cost: $0.031000

Top tools
  5x find_room

Loop hotspots
  3x find_room  (regression.json)
```

Use `evaltrace stats examples/cassettes/regression.json` to inspect one run. The command ranks up to ten tools, averages latency across calls, and sums recorded usage. Loop counts reset for each file and respect the project's `max_loops` and `ignore_fields`.

### GitHub Actions · batch check

After checkout, installation, and candidate generation, add this step to your job. The input directories must already exist. The shell propagates the policy exit code.

```yaml
- name: Compare agent scenarios
  run: evaltrace run suite/baseline suite/candidate --policy evaltrace.yaml --format markdown >> "$GITHUB_STEP_SUMMARY"
```

### GitHub Actions · single-pair PR comments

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
      - uses: SubhodeepRoy17/evaltrace@f818a31fa092bcbda48d506437a64f5836f12bcd
        id: evaltrace
        with:
          baseline: examples/cassettes/baseline.json
          candidate: examples/cassettes/candidate.json
          policy: evaltrace.yaml
          github_token: ${{ github.event.pull_request.head.repo.full_name == github.repository && github.token || '' }}
```

The [composite action](action.yml) writes Markdown to the job summary and exposes the report path as `steps.evaltrace.outputs.report`. With a writable `github_token` input or `GITHUB_TOKEN` environment variable, it creates or updates a PR comment before enforcing the policy. The snippet skips comments on fork PRs. Make the `compare` check required to block merges on failure.

<details>
<summary>Example PR comment · sample booking run</summary>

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

</details>

## MCP Proxy

For a stdio server normally launched as `python server.py`, set your MCP client's server command to the first line. End the recording session, then switch to the second line.

```bash
evaltrace proxy --record cassettes/mcp.json -- python server.py
evaltrace proxy --replay cassettes/mcp.json -- python server.py
```

Keep the `--` before the server command. Both modes launch the server and forward initialization, tool discovery, and notifications. Replay answers `tools/call` locally in recorded order. A mismatch returns a JSON-RPC error without forwarding the request. Omit both flags for plain forwarding.

## Pytest Plugin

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

## Policy

Run `evaltrace init` in a new project to create `evaltrace.yaml`. It preserves existing files. The CLI reads the policy from the current directory or uses the defaults below.

```yaml
fail_on_new_tool: true
fail_on_missing_tool: true
max_cost_increase_pct: 20.0
max_loops: 2
ignore_fields: []
custom_redaction_patterns: []
```

<details>
<summary>Advanced evaltrace.yaml options and threshold behavior</summary>

| Field | When the candidate fails |
| --- | --- |
| `fail_on_new_tool` | A tool name appears for the first time and this check is enabled. |
| `fail_on_missing_tool` | A baseline tool name disappears entirely and this check is enabled. |
| `max_cost_increase_pct` | Total cost grows by more than the limit. Any positive cost above a zero baseline fails. |
| `max_loops` | The same tool and arguments occur more than this many times, even with intervening calls. The default allows two and fails on the third. |

### Dynamic arguments and custom secrets

Replace the two empty lists in `evaltrace.yaml` in the working directory. Use single quotes for Python regular expressions so YAML preserves backslashes.

```yaml
ignore_fields:
  - args.timestamp
  - metadata.request_id
  - args.items.trace_id
custom_redaction_patterns:
  - 'corp-[A-Z0-9]{12}'
  - 'employee-\d+'
```

- **Ignore during comparison.** Paths start at the tool arguments. The `args.` prefix is optional. `metadata.request_id` targets a nested argument, and `args.items.trace_id` skips the ID in each list item. Diff and fuzzy replay ignore these paths. Strict replay checks them. Calls differing only in ignored fields count toward the same loop.
- **Mask during recording.** Custom patterns supplement built-in masks. For example, `employee-1234` becomes `[REDACTED]` in recorded text. Keep the same rules for replay and MCP sessions. Ignored fields remain in the cassette unless redacted.
- **Check existing files.** Run `evaltrace doctor cassettes/booking.json` to look for unmasked matches. The scan leaves the file unchanged.

### Override the policy for a comparison

Use `--policy PATH` to select a different YAML file. Partial files inherit the remaining defaults. For example, to allow new tools and tighten the cost limit, save this as `review.yaml`.

```yaml
fail_on_new_tool: false
max_cost_increase_pct: 5.0
```

```bash
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json --policy review.yaml
```

This comparison exits **1** because the sample cost rose 10%. Supply `total_cost_usd` in recording metadata to enable meaningful cost comparisons. EvalTrace does not calculate API prices.

</details>

## Roadmap

These ideas are open for discussion.

- Add cassette migration tools for future schema versions.
- Add a preview of which argument paths a policy ignores.

## Contributing

First contribution? A small reproduction or regression test is a great place to start.

- [CONTRIBUTING.md](CONTRIBUTING.md) · Set up Python or WSL, run `pytest`, and submit a focused pull request.
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) · Read the community standards and reporting process.
- [SECURITY.md](SECURITY.md) · Report redaction bypasses and proxy vulnerabilities privately.


---

**EvalTrace** · [MIT License](LICENSE) · Copyright © 2026 Subhodeep Roy
