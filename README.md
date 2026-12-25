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

![EvalTrace flags an invented coupon_code and three identical find_room calls, then exits with code 1](docs/evaltrace-diff.gif)

**[Quickstart](#quickstart) · [Why EvalTrace?](#why-evaltrace) · [MCP Proxy](#mcp-proxy) · [Pytest Plugin](#pytest-plugin) · [Policy](#policy) · [CI/CD](#cicd)**

</div>

## Quickstart

Record a tool call, replay it offline, and compare two runs in about a minute. No API key required.

### 01 / Install from source

Use Python 3.11+ in Bash. The `dev` extra includes pytest.

```bash
git clone https://github.com/SubhodeepRoy17/evaltrace.git
cd evaltrace
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Run `evaltrace` for the command menu or `evaltrace --no-banner --help` for compact help.

### 02 / Record once, replay offline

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

### 03 / Inspect and compare

Check a recording before sharing it. This example uses the [sample baseline](examples/cassettes/baseline.json) so the timing is reproducible.

```console
$ evaltrace doctor examples/cassettes/baseline.json
Events: 1
Unique tools: 1
Total cost: $0.010000
Total latency: 100.00 ms
No potential secrets or PII detected.
```

`doctor` exits **1** for unreadable files, schema errors, or suspected credentials. Possible email addresses, phone numbers, and US Social Security numbers produce warnings. Review the file yourself too, since pattern matching can miss sensitive data.

```console
$ evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json
Evaltrace | PASS
0 added, 0 removed, 0 reordered, 1 argument changes, 0 loops, 0 failures
Cost +10.00%  |  Latency -10.00%

Argument diffs
  - find_room #1 /city  "Lisbon" -> "Porto"
```

**Why did this pass?** The city changed and cost rose 10%. The default policy reports argument changes and allows cost increases up to 20%. Strict replay would reject the changed city.

## Why EvalTrace?

An agent can return the right booking confirmation after making three redundant lookups. EvalTrace lets you test the calls behind the answer.

| Record | Replay | Compare |
| --- | --- | --- |
| **Python** · Trace sync and async tools with `@trace`. | **Offline** · Reuse recorded results and errors without rerunning traced tools. | **CLI** · Inspect call order, argument changes, loops, and cost. |
| **MCP** · Capture stdio tool calls without editing the server. | **pytest** · Give each test a cassette through one fixture. | **CI/CD** · Fail on policy violations and update a PR comment. |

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
from evaltrace.formatters import format_github_markdown, format_html, format_json, format_terminal
from evaltrace.schema import load_json, save_json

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

## Batch runs and usage stats

Put one scenario per JSON file in each directory. Use the same filename for both
recordings, such as `baseline/booking.json` and `candidate/booking.json`.

```bash
evaltrace run baseline/ candidate/ --policy evaltrace.yaml
evaltrace run baseline/ candidate/ --format json --output suite.json
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json --format json
evaltrace stats examples/cassettes/
evaltrace stats examples/cassettes/regression.json
```

- **run** pairs top-level `.json` files by exact filename. The summary counts each
  name once as passed, failed, or missing. A failure or a missing file on either
  side exits **1**. Invalid inputs or two empty directories exit **2**.
- **Cost delta** compares summed costs across matched pairs, including failed
  comparisons. JSON uses `null` when no pairs exist or cost rises from zero.
- **JSON** from `diff` contains the full comparison. A suite has a `passed`
  boolean, a `summary` object, and a filename-sorted `results` array. Each entry
  includes the comparison in `report` or identifies the `missing_side`.
  Keep JSON reports outside the input directories.
- **stats** ranks the ten most called tools, averages latency across calls,
  and sums recorded tokens and cost. Loop counts reset for each cassette and
  respect `max_loops` and `ignore_fields` in the current project policy.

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

```yaml
ignore_fields:
  - args.timestamp
  - metadata.request_id
  - args.items.trace_id
custom_redaction_patterns:
  - 'corp-[A-Z0-9]{12}'
  - 'employee-\d+'
```

Paths are relative to the tool arguments, with an optional `args.` prefix.
For example, `metadata.request_id` selects a field in the tool's `metadata`
argument. Lists apply the remaining path to every element. Diff and fuzzy replay
ignore those fields without changing the saved cassette. Calls differing only in
ignored fields count toward the same loop. Strict replay keeps checking them.
Fuzzy replay also applies its existing `volatile_keys` setting.

Recording, replay, the MCP proxy, and `doctor` read `evaltrace.yaml` from the
working directory. Use single-quoted Python regular expressions in YAML.
Recording replaces matching text with `[REDACTED]` alongside the built-in masks.
Use the same patterns for replay. Run `evaltrace doctor` on older cassettes to
detect unmasked matches. Ignoring a field does not redact its contents.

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

## CI/CD

`evaltrace diff` matches identical calls first, then pairs remaining calls by tool name in order. Argument changes, reordered calls, and latency changes alone do not fail the comparison. Tool result contents are not graded.

Both `diff` and `run` accept `--format terminal` (default), `--format markdown`, `--format html`, and `--format json`. Add `--output PATH` to save the report even when the policy fails.

| `evaltrace diff` exit code | Meaning |
| --- | --- |
| `0` | Policy passed |
| `1` | Policy failed |
| `2` | Invalid input, usage error, or report write failure |

### GitHub Actions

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

## Roadmap

These ideas are open for discussion.

- Add cassette migration tools for future schema versions.
- Add a preview of which argument paths a policy ignores.

## Contributing

Read the [contributing guide](CONTRIBUTING.md) for local setup, tests, and how to add matchers or formatters. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md) and [report vulnerabilities privately](SECURITY.md).

---

**EvalTrace** · [MIT License](LICENSE) · Copyright © 2026 Subhodeep Roy
