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
[![MCP Compatible](https://img.shields.io/badge/MCP-Compatible-772953?style=flat-square)](#zero-code-mcp-proxy)
[![Pytest](https://img.shields.io/badge/Pytest-Plugin-0A83CD?style=flat-square&logo=pytest&logoColor=white)](#pytest-native-mode)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome-16805D?style=flat-square&logo=github&logoColor=white)](CONTRIBUTING.md)

**[Quickstart](#quickstart) · [Terminal Commands](#terminal-command-reference) · [Features](#features) · [MCP Proxy](#zero-code-mcp-proxy) · [Pytest](#pytest-native-mode) · [CI/CD](#cicd) · [Contributing](#contributing)**

![EvalTrace flags a repeated tool call and exits with code 1](https://raw.githubusercontent.com/SubhodeepRoy17/evaltrace/main/docs/evaltrace-diff.gif)

</div>

**[v1.3.1 security patch](CHANGELOG.md#v131)** · [Fail-closed credential verification](#security--privacy-limitations)

## Quickstart

### 1. Install in your repository

From your project root, use an active Python 3.11+ virtual environment. Skip `init` if you already have an `evaltrace.yaml` policy.

```bash
pip install evaltrace
evaltrace version
evaltrace init
```

### 2. Trace your tools

Save this as `agent.py`. Replace `process` with your own sync or async tool. Only calls wrapped with `@trace` are recorded and replayed.

```python
from evaltrace import EvalTraceSession, trace


@trace
def process(value: str) -> str:
    print("Running tool")
    return value.strip()


if __name__ == "__main__":
    with EvalTraceSession():
        print(process(" input "))
```

### 3. Record, replay, and compare

A cassette is a JSON file containing ordered tool calls and their outcomes. Run these commands in Bash. Review recordings for sensitive data before committing or sharing them.

```bash
export EVALTRACE_CASSETTE=cassettes/baseline.json
EVALTRACE_MODE=record python agent.py
evaltrace doctor "$EVALTRACE_CASSETTE"
EVALTRACE_MODE=replay python agent.py

export EVALTRACE_CASSETTE=cassettes/candidate.json
EVALTRACE_MODE=record python agent.py
evaltrace doctor "$EVALTRACE_CASSETTE"
evaltrace diff cassettes/baseline.json cassettes/candidate.json
```

Replay prints the saved result without printing `Running tool`. Untraced code still runs. Use `EVALTRACE_MODE=off` to run normally. To test a change, make it before recording the candidate.

### 4. Connect GitHub Actions

Commit your reviewed cassettes and policy, then save this workflow as `.github/workflows/evaltrace.yml`. Alternatively, generate the candidate in a step before the comparison. The [action](action.yml) accepts file paths in both directory inputs and writes a job summary.

```yaml
name: EvalTrace
on: [pull_request]
permissions:
  contents: read
jobs:
  compare:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
      - uses: SubhodeepRoy17/evaltrace@v1.3.1
        with:
          baseline_dir: cassettes/baseline.json
          candidate_dir: cassettes/candidate.json
          evaltrace_version: '1.3.1'
          comment_on_pr: 'false'
```

A policy failure exits with code 1. Make the `compare` check required to block merges on regressions. See [CI/CD](#cicd) for the updated action’s directory inputs and PR comments.

## Development checkout

### Install from source

Run this from the EvalTrace checkout to test local changes. The `dev` extra includes pytest.

```bash
python -m pip install -e '.[dev]'
```

### Benchmarks

From an [editable checkout](#install-from-source), run the full benchmark or set a time budget for selected sizes.

```bash
python benchmarks/bench_evaltrace.py
python benchmarks/bench_evaltrace.py --sizes 1000 5000 --max-ms-per-1000 1500
```

The default run measures 100, 1,000, and 5,000 calls. It reports recording overhead versus bare calls, throughput, elapsed time, and peak Python memory for recording, replay, diff, and redacted JSON generation. The second command exits 1 if any EvalTrace stage exceeds 1,500 ms per 1,000 calls. [Compare runs on the same machine](benchmarks/README.md).

### Switch SDK modes without editing your agent

Wrap an existing registry once and call tools through the returned dictionary. Save this as `agent.py` in your own project.

```python
from evaltrace import EvalTraceSession, trace, wrap_tools


def double(value: int) -> int:
    return value * 2


@trace(name="text.normalize", metadata=lambda text: {"length": len(text)})
def normalize(text: str) -> str:
    return text.strip().lower()


tools = wrap_tools({"math.double": double})

with EvalTraceSession():
    print(tools["math.double"](3), normalize(" READY "))
```

```bash
export EVALTRACE_CASSETTE=cassettes/session.json
EVALTRACE_MODE=record python agent.py
EVALTRACE_MODE=replay python agent.py
EVALTRACE_MODE=off python agent.py
```

- `off` is the default. Both `record` and `replay` require a cassette path. Replay uses strict matching.
- Registry keys become tool names. The original registry stays unchanged. Use the same context around awaited tools inside an async function.
- `@trace` accepts a metadata mapping or a synchronous callback taking zero arguments or the tool’s arguments. EvalTrace snapshots and redacts metadata during recording only. A failing provider leaves metadata empty. Metadata does not affect replay matching.
- Readers predating event metadata, including the PyPI 1.0.0 release, reject events with nonempty metadata. Empty metadata is omitted from saved traces.

## Security & Privacy Limitations

Set `EVALTRACE_FINGERPRINT_KEY` to a private, randomly generated secret before recording to enable credential fingerprinting. For calls with masked arguments, EvalTrace stores an HMAC-SHA-256 digest in `args_fingerprint`. Keep the key in a local or CI secret store and use the same key and redaction rules for replay.

- **Strict replay fails closed.** For each matched event with a fingerprint, a missing, empty, whitespace-only, or incorrect `EVALTRACE_FINGERPRINT_KEY` rejects the call. A changed credential also fails, even if both values appear as `[REDACTED]`. Sync and async Python raise `CassetteMismatchError`. MCP returns a sanitized JSON-RPC error. Verification failures leave the event available for retry without running the tool.
- **Fuzzy replay enforces the same check.** Calls may arrive out of order and nonsecret values such as `request_id` may change. After filtering volatile and ignored fields, EvalTrace selects the first remaining event in recording order with the same tool name and sanitized arguments. It verifies that event using the digest computed **before filtering**, so masked credentials in ignored fields still count. If verification fails, replay stops matching that call and never tries a later candidate.
- **Mismatch diagnostics** omit tool names and arguments throughout replay when a key is configured or any event has a fingerprint. This also applies to unexpected calls after the last recorded event.
- **Legacy cassettes remain compatible.** Events without `args_fingerprint` use sanitized matching and require no key. Different passwords can therefore match the same `[REDACTED]` value. Re-record with a key to protect those calls.
- **Replay returns the stored result.** The live caller gets the original result. EvalTrace redacts recognized credentials and custom pattern matches before storage, so replay intentionally returns masked values in their place. Review cassettes with `evaltrace doctor` before sharing. Unrecognized sensitive data can still appear in recordings.

## Terminal Command Reference

Run these Bash examples from the EvalTrace repository root after [installation](#install-from-source). Run `evaltrace init` once if the checkout has no policy. Use `evaltrace --no-banner --help` for compact help and `evaltrace diff --help` for command-specific options.

### CI cheat sheet

Prefix each subcommand with `evaltrace`. Invalid CLI arguments generally exit with code `2`.

| Command | Purpose | CI Exit Code |
| --- | --- | --- |
| `evaltrace` · `version` | Show help or the installed version | `0` |
| `init` · `init --project` | Create a policy or scaffold a repository | `0` success · `1` setup failed or plain init found a policy |
| `record` · `replay` | Run a Python script with traced tools | `0` success · `1` mismatch · `2` input error · script failures propagate |
| `doctor` | Validate schema and scan for leaks | `0` clean or PII warning · `1` secret or validation/read error |
| `redact` | Mask credentials and personal data | `0` success · `2` error |
| `inspect` · `stats` | Inspect calls or summarize usage | `0` success · `2` error |
| `merge` | Combine recordings in order | `0` success · `2` error |
| `diff` | Compare a baseline and candidate | `0` pass · `1` policy failure · `2` error |
| `diff --watch` | Refresh a terminal report on save | `0` on Ctrl+C · `2` startup error |
| `compare-many` | Rank runs against one baseline | `0` all pass · `1` any failure · `2` error |
| `run` | Compare directories by filename | `0` pass · `1` failure or missing pair · `2` error |
| `proxy` | Forward, record, or replay MCP calls | Server exit status or `0` on HTTP or offline client EOF · `2` setup error |
| `import` · `export` | Convert JSONL or generate Mermaid | `0` success · `2` error |
| `pytest --evaltrace-mode=…` | Apply a cassette to a test | pytest exit status |

### Setup & Health Check

Install from a local checkout in an active virtual environment. The package registers the pytest plugin automatically. The `dev` extra installs pytest.

```bash
python -m pip install -e '.[dev]'
evaltrace
evaltrace version
evaltrace --help
evaltrace --no-banner --help
```

**Set up your own repository.** Run `evaltrace init --project` in its root, or pass a target directory. The command creates missing files and preserves existing ones. Plain `evaltrace init` only creates `evaltrace.yaml` and exits 1 if it exists.

```bash
evaltrace init --project ./my-agent
```

```text
my-agent/
├── evaltrace.yaml
├── cassettes/.gitkeep
└── .github/workflows/evaltrace.yml
```

The generated PR workflow pins EvalTrace to the installed version (for example, `evaltrace==1.3.1`). Update the pin in the workflow when upgrading. Re-running `init --project` preserves existing workflows.

The workflow checks top-level `cassettes/*.json` files with `doctor`, compares matching names against the base branch, and flags removed recordings. It accepts an empty directory. Review and redact traces before committing them.

**Record and replay a Python script.** From the project root, point both commands at your own script containing `@trace` tools. Leave `EVALTRACE_MODE` unset when the CLI controls the session.

```bash
evaltrace record cassettes/run.json agent.py
evaltrace replay cassettes/run.json agent.py
evaltrace replay --mode fuzzy cassettes/run.json agent.py
```

Append `--` followed by any script arguments to each command. Recording replaces the specified cassette. Replay defaults to `--mode strict`. Both commands execute the script, including untraced code. Only decorated calls receive saved responses during replay.

**Check and clean a cassette.** The following commands use the sample data in the EvalTrace checkout.

```bash
evaltrace doctor examples/cassettes/baseline.json
evaltrace redact examples/cassettes/baseline.json
evaltrace redact examples/cassettes/baseline.json --policy evaltrace.yaml --output clean.json
evaltrace redact clean.json --in-place
evaltrace doctor clean.json
```

`redact` prints JSON by default. Choose **either** `--output` for a copy **or** `--in-place` to replace the source. `doctor` and `redact` read the current directory’s policy when present. Only `redact` accepts a policy override here. Review the result before sharing it, even when `doctor` passes.

The phone scanner recognizes formatted numbers such as `415-555-0100` and `+14155550100`. Bare ten-digit strings can be IDs or timestamps, so use a `phone` or `phone_number` field for unformatted numbers, or configure a custom pattern.

### Inject a replay fault

Use the Quickstart’s `agent.py` and recorded baseline. The following command simulates a timeout on every matched `process` call without running the tool or changing the cassette.

```bash
evaltrace replay cassettes/baseline.json agent.py --fault-tool process --fault-type timeout
```

```text
Injected timeout for tool 'process' at call index 0
```

An uncaught fault exits 1. Supply both flags together. The pair replaces the policy’s fault rules for this run. Choose `timeout`, `rate_limit`, or `runtime_error`. For a specific occurrence or a repeatable probability, configure [seeded fault rules](#replay-fault-rules) and omit the flags.

### Check staged cassettes with pre-commit

Add these four lines to `.pre-commit-config.yaml`. If you already have a `repos:` list, append just the repository entry.

```yaml
repos:
  - repo: https://github.com/SubhodeepRoy17/evaltrace
    rev: v1.3.1
    hooks: [{id: evaltrace-doctor}]
```

The [hook manifest](.pre-commit-hooks.yaml) registers `evaltrace-doctor`. Install it in your project using Python 3.11+ and check tracked cassettes once.

```bash
python -m pip install pre-commit
pre-commit install
pre-commit run evaltrace-doctor --all-files
```

On commit, the hook runs `evaltrace doctor --quiet --` with staged JSON paths under any `cassettes/` directory, including nested suites. Clean files produce no diagnostics. Schema errors, unreadable files, invalid policies, and suspected secrets block the commit. Potential personal information produces a warning. Run the same check manually on one or more files.

```bash
evaltrace doctor --quiet -- cassettes/baseline.json cassettes/candidate.json
```

### Inspecting & Analyzing Traces

```bash
evaltrace inspect examples/cassettes/regression.json
evaltrace inspect examples/cassettes/regression.json --full
evaltrace stats examples/cassettes/baseline.json
evaltrace stats examples/cassettes/
evaltrace merge examples/cassettes/baseline.json examples/cassettes/candidate.json --output merged.json
```

- **Inspect** shows a timeline with bars scaled to the slowest call. `--full` expands masked previews. A dash means per-call usage is unavailable.
- **Stats** ranks up to ten tools by call count, averages latency across calls, and shows loop hotspots per cassette.
- **Merge** takes two or more files, preserves input order, renumbers calls, and sums tokens, cost, and call latency. Overlapping calls each count in full. Merges, stats, and suite summaries add dollar amounts as decimals before converting the total to a JSON number.

### Diffing & Regression Gates

```bash
base=examples/cassettes/baseline.json
next=examples/cassettes/candidate.json

evaltrace diff "$base" "$next" --policy evaltrace.yaml --format terminal
evaltrace diff "$base" "$next" --format markdown --output report.md
evaltrace diff "$base" "$next" --format html --output report.html
evaltrace diff "$base" "$next" --format json --output report.json
```

```text
Evaltrace | FAIL
0 added, 0 removed, 0 reordered, 1 argument change, 0 result changes, 0 loops, 1 failure
Cost +10.00%  |  Latency -10.00%

Failures
  - Tool arguments changed in 1 matched call

Argument diffs
  - find_room #1 /city  "Lisbon" -> "Porto"
```

The sample changes the city argument, so the starter policy exits 1. Set `fail_on_argument_change: false` for advisory reporting.

**Check tool results.** EvalTrace compares each matched call’s result, including nested objects and arrays. JSON reports list changes in `result_diffs` with paths relative to the result. An empty path means the whole result changed. Result changes are advisory by default. Set `fail_on_result_change: true` in `evaltrace.yaml` to make them fail CI.

**Watch a pair locally.** Changes to either cassette or the policy refresh the report. Watch mode requires terminal output on stdout. Press Ctrl+C to stop. Use a one-shot comparison for a CI exit code.

```bash
evaltrace diff --watch examples/cassettes/baseline.json examples/cassettes/candidate.json --policy evaltrace.yaml
```

**Gate a batch.** Match each scenario by filename and write reports outside the input directories.

```bash
mkdir -p suite/baseline suite/candidate
cp examples/cassettes/baseline.json suite/baseline/booking.json
cp examples/cassettes/candidate.json suite/candidate/booking.json

evaltrace run suite/baseline suite/candidate --policy evaltrace.yaml
evaltrace run suite/baseline suite/candidate --format json --output suite.json
```

Both `diff` and `run` support `--format terminal` (default), `markdown`, `html`, and `json`. Omit `--output` to print to stdout. Reports are written even on policy failure. The suite compares top-level `.json` files and calculates the cost delta across matched pairs. Two empty directories are an input error.

### Rank runs against one baseline

Use `compare-many` to compare model or prompt revisions for the same scenario. It reads saved cassettes without executing tools. Pass one baseline followed by one or more candidate paths. These examples use the EvalTrace checkout and intentionally exit 1 because one candidate fails.

```bash
# Allow argument changes for this ranking while keeping the loop gate.
echo 'fail_on_argument_change: false' > ranking.yaml
runs=examples/cassettes
files=("$runs/baseline.json" "$runs/candidate.json" "$runs/regression.json")
evaltrace compare-many "${files[@]}" --policy ranking.yaml
evaltrace compare-many "${files[@]}" --policy ranking.yaml --format markdown --output leaderboard.md
evaltrace compare-many "${files[@]}" --policy ranking.yaml --format json --output leaderboard.json
```

| Rank | Candidate | Model | Status | Cost (USD) | Cost delta | Latency (ms) | Loops |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| **1 BEST** | examples/cassettes/candidate.json | mock | PASS | $0.011000 | +10.00% | 90.00 | 0 |
| 2 | examples/cassettes/regression.json | mock | FAIL | $0.010000 | +0.00% | 300.00 | 1 |

The cheaper run fails the loop check, so the command exits 1. Passing runs rank first, ordered by lowest recorded cost, then lowest summed tool latency, then path. If all fail, no run gets the **BEST** label. Loops count distinct repeated call patterns that exceed the policy limit.

Use `--format markdown` for a PR or `--format json` for ranked `results`, failure reasons, and `best_candidate` (`null` when none pass). Add `--output PATH` to save the report or `--policy PATH` to select a policy.

### Zero-Code MCP Proxy

Configure your MCP client to launch the first command, replacing `python server.py` with your server command. Let the client initialize, list tools, and call a tool. End the session so EvalTrace saves the cassette. For **fully offline replay**, launch the second command with no server command or URL.

```bash
evaltrace proxy --record cassettes/mcp.json -- python server.py
evaltrace proxy --replay cassettes/mcp.json
```

The proxy answers `initialize` with recorded server capabilities, `tools/list` with saved tool schemas, and `tools/call` with recorded outcomes in order. It starts no upstream process and makes no network requests. It also answers `ping`, accepts notifications silently, and serves recorded `resources/list` and `prompts/list` pages.

An unrecorded method or discovery page returns JSON-RPC error `-32601`. A tool mismatch returns `-32000` and leaves the expected call available for retry.

**Legacy cassettes** contain only tool calls. Supply the upstream to forward initialization, discovery, and notifications while replaying tool calls locally. This also works with newer recordings.

```bash
evaltrace proxy --replay cassettes/mcp.json -- python server.py
evaltrace proxy -- python server.py
```

#### Remote HTTP and SSE servers

Keep the MCP client on stdio. Use `--url` for a remote upstream and omit it for offline replay. Replace the URL below with your HTTP or HTTPS endpoint. Choose one command per session. Use at most one of `--record` and `--replay`.

```bash
MCP_URL=http://127.0.0.1:8000/mcp
evaltrace proxy --url "$MCP_URL" --record cassettes/remote.json
evaltrace proxy --replay cassettes/remote.json
evaltrace proxy --url "$MCP_URL"
```

The proxy accepts JSON or SSE responses to HTTP POST requests and supports legacy SSE endpoint discovery during initialization. It processes one client request at a time, forwarding progress notifications while awaiting a reply. Servers that require concurrent client requests or background event delivery are outside this mode’s scope.

Both transports use the same cassette format. For legacy recordings, use `evaltrace proxy --url "$MCP_URL" --replay cassettes/remote.json` to forward non-tool messages to the remote server.

<details>
<summary>Try record and replay with the included mock server</summary>

The mock responds to a pair of requests in reverse order. The second call deliberately exercises the error path.

```bash
mkdir -p cassettes
cat > cassettes/requests.jsonl <<'JSONL'
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"echo","arguments":{}}}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"missing","arguments":{}}}
JSONL
evaltrace proxy --record cassettes/mcp.json -- python tests/mock_mcp_server.py cassettes/live.log < cassettes/requests.jsonl
evaltrace proxy --replay cassettes/mcp.json -- python tests/mock_mcp_server.py cassettes/replay.log < cassettes/requests.jsonl
test ! -s cassettes/replay.log
```

</details>

### Import / Export

```bash
evaltrace export examples/cassettes/regression.json --format jsonl --output calls.jsonl
evaltrace import calls.jsonl --output restored.json
evaltrace export restored.json --format mermaid --output trace.mmd
evaltrace export restored.json --format mermaid
```

`import` requires `--output`. Both export formats print to stdout when you omit it. Paste the last command’s output into a Mermaid code fence to show the three lookups in a PR.

```mermaid
sequenceDiagram
    participant Agent
    participant Tool1 as find_room
    Agent->>Tool1: call
    Tool1-->>Agent: ok (100.00 ms)
    Agent->>Tool1: call
    Tool1-->>Agent: ok (100.00 ms)
    Agent->>Tool1: call
    Tool1-->>Agent: ok (100.00 ms)
```

<details>
<summary>JSONL fields and defaults</summary>

JSONL accepts one tool call per line. For example, this is a complete input line.

```json
{"tool_name":"find_room","args":{"city":"Lisbon"},"result":{"room":"B12"},"latency":100,"error":null}
```

Both `latency` and `latency_ms` use milliseconds. Missing IDs are numbered from 1. Missing timestamps default to the run timestamp or the Unix epoch. EvalTrace stores run metadata under `_evaltrace` on the first line, including for an empty trace. JSONL preserves raw payloads, so run `evaltrace redact` before sharing sensitive logs.

</details>

### Pytest Native Mode

The installed plugin activates for tests requesting `evaltrace_cassette`. Create this example in a checkout where `tests/test_booking.py` is unused.

```bash
cat > tests/test_booking.py <<'PY'
from evaltrace.recorder import trace


@trace
def lookup(city: str) -> str:
    return f"{city}/B12"


def test_booking(evaltrace_cassette):
    assert lookup("Lisbon") == "Lisbon/B12"
PY

pytest tests/test_booking.py --evaltrace-mode=record
pytest tests/test_booking.py --evaltrace-mode=replay
pytest tests/test_booking.py --evaltrace-mode=off
```

The fixture yields a `Path`. Recording replaces `tests/cassettes/test_booking.json`. Replay is strict and fails if the cassette is missing. Use unique test names across modules because they share the same cassette directory. The default `--evaltrace-mode=off` runs tools normally. Tests that omit the fixture are unaffected.

### Shell Autocomplete

Preview the completion script for the detected shell, then install it and restart your shell.

```bash
evaltrace --show-completion
evaltrace --install-completion
```

## Features

| When you need to… | Use |
| --- | --- |
| Reproduce tool responses and exceptions offline | [Strict or fuzzy replay](#replay-and-reports) for sync and async tools |
| Capture a stdio or HTTP/SSE server without changing its code | [MCP proxy](#zero-code-mcp-proxy) |
| Catch loops, tool changes, or cost increases | [Policy checks](#policy) on one pair or a batch |
| Investigate a slow or repetitive run | [Timeline and usage statistics](#inspecting--analyzing-traces) |
| Check a recording before sharing it | [Doctor and redaction](#setup--health-check) |
| Share results with reviewers | [HTML, Markdown, JSON](#diffing--regression-gates) or [Mermaid](#import--export) |
| Turn a regression into a repeatable test | [Pytest fixture](#pytest-native-mode) |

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

**Strict replay** checks the tool name, sanitized bound JSON arguments, call order, and any recorded [credential fingerprint](#security--privacy-limitations). A changed, extra, or missing call raises `CassetteMismatchError`. Each recorded call can be consumed once.

<details>
<summary>Fuzzy replay with volatile arguments</summary>

Fuzzy mode allows reordered calls and ignores `timestamp`, `uuid`, and `request_id` at any depth. Pass `volatile_keys` to replace the default set. This example reuses the quickstart cassette and ignores a new request nonce.

```python
from evaltrace.recorder import trace
from evaltrace.replayer import replay

@trace
def process(value: str, nonce: str) -> str:
    raise AssertionError("Live lookup during replay")

with replay("cassettes/baseline.json", mode="fuzzy", volatile_keys={"nonce"}):
    assert process(" input ", nonce="req-42") == "input"
```

</details>

<details>
<summary>HTML report preview · timelines, argument changes, and failures</summary>

```bash
evaltrace diff examples/cassettes/baseline.json examples/cassettes/candidate.json \
  --policy evaltrace.yaml --format html --output report.html
```

Open `report.html` in a browser. The self-contained file works offline. With the starter policy, the sample pair shows **FAIL** · cost **+10.00%** · latency **−10.00%** · **0 loops**.

| Tool-call timeline | Baseline | Candidate |
| --- | --- | --- |
| Call #1 | `find_room` · 100.00 ms | `find_room` · 90.00 ms |
| Expanded `/city` argument | `"Lisbon"` | `"Porto"` |

Expand individual argument and result changes to inspect the JSON values. Failed reports highlight policy violations and affected calls.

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

- `record(path, metadata=None, *, policy=None)` yields a `Cassette` and saves it on exit. `replay(path, mode="strict", *, volatile_keys=..., policy=None, fault_rules=None, seed=None)` loads it for playback.
- `load_json(path)` and `save_json(cassette, path)` read and write version `"1.0"` cassettes. The top-level fields are `version`, `metadata`, `events`, and optional `mcp_interactions` for MCP lifecycle exchanges.
- Metadata accepts `model`, `prompt_hash`, `timestamp`, `total_tokens`, and `total_cost_usd`. Supply usage and cost yourself. Both default to zero.
- Each event has `id`, `tool_name`, `args`, `result`, `error`, `latency_ms`, `timestamp`, and optional `metadata` and `args_fingerprint`. Replay restores supported built-in exceptions and uses `RuntimeError` for unknown types.
- `diff_cassettes(baseline, candidate, policy=None)` returns a `DiffReport`. Pass `load_policy()` to read `evaltrace.yaml` explicitly in Python. All four formatters accept a report and return a string.

</details>

## Policy

Run `evaltrace init` in a new project to create `evaltrace.yaml`. It preserves existing files. Commands that use a policy read it from the current directory by default. The starter settings are shown below.

```yaml
fail_on_new_tool: true
fail_on_missing_tool: true
fail_on_argument_change: true
fail_on_result_change: false
fail_on_reordered_calls: false
max_cost_increase_pct: 20.0
max_latency_increase_pct: null
max_loops: 2
ignore_fields: []
custom_redaction_patterns: []
fault_seed: 0
fault_rules: []
```

| Gate | Starter value | What fails CI when enabled |
| --- | --- | --- |
| `fail_on_argument_change` | `true` | A matched call’s arguments change after ignored fields are removed. |
| `fail_on_result_change` | `false` | A matched call’s JSON result changes, including nested values outside ignored paths. |
| `fail_on_reordered_calls` | `false` | Matched calls change relative order. An insertion alone does not count. |
| `max_latency_increase_pct` | `null` | Summed tool latency grows by more than the limit. With a zero baseline, any positive latency fails. |

For example, `max_latency_increase_pct: 10` allows a rise from 100 ms to 110 ms. Set it to `null` to disable the latency gate. Disabled gates still report changes.

**Upgrading from v1.2.x** — With no policy file or a YAML file that omits `fail_on_argument_change`, argument changes remain advisory. New `Policy()` instances and policies generated by `evaltrace init` enable this check.

Reports mask sensitive fields after comparison. A change can trigger a failure even when both displayed values are `[REDACTED]`. Pass `load_policy()` to `diff_cassettes` to apply custom patterns to the returned Python report.

### Replay fault rules

To test recovery from a temporary failure offline, add a rule to `evaltrace.yaml`. This rule gives the second matched call to `process` a 50% chance of timing out. The same seed, ordered rules, and matched call sequence reproduce the same decisions in CI.

```yaml
fault_seed: 42
fault_rules:
  - tool_name: process
    error_type: timeout
    message: "Deadline exceeded"
    probability: 0.5
    on_call_index: 1
```

Call indexes start at zero for each tool and follow replay order, including in fuzzy mode. Omit `on_call_index` to target every occurrence. Probability defaults to 1. The first triggered rule consumes the matching call and replaces its saved outcome without changing the file. A retry needs its own recorded call.

In Python, pass dictionaries or `FaultRule` instances to replace the YAML rules. Pass `fault_rules=[]` to disable them. Each session resets its own random generator. The `seed` argument overrides `fault_seed`, which defaults to zero.

```python
from agent import process
from evaltrace import FaultRule, RateLimitError, replay

rule = FaultRule(tool_name="process", error_type="rate_limit", probability=0.5)
with replay("cassettes/baseline.json", fault_rules=[rule], seed=1):
    try:
        process(" input ")
    except RateLimitError:
        print("Rate limit handled")
```

Handle timeouts with `TimeoutError`, rate limits with `evaltrace.RateLimitError`, and runtime failures with `RuntimeError`. Catch `evaltrace.InjectedFault` to handle all simulated errors. Rules apply to Python replay, including the script CLI, SDK sessions, and pytest fixture. MCP proxy playback is separate.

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
  - result.request_id
  - result.items.*.id
custom_redaction_patterns:
  - 'corp-[A-Z0-9]{12}'
  - 'employee-\d+'
```

- **Ignore during comparison.** Use `args.` for arguments and `result.` for returned values. Unprefixed paths such as `metadata.request_id` still target arguments. Use `args.result.request_id` for an argument named `result`. The wildcard in `result.items.*.id` selects each list element. The shorter `result.items.id` also works. Filtered arguments drive matching, ordering, loop detection, and fuzzy replay. Result paths affect result comparison only. Strict replay checks all arguments.
- **Mask during recording.** Custom patterns supplement built-in masks. For example, `employee-1234` becomes `[REDACTED]` in recorded text. Keep the same rules for replay and MCP sessions. Ignored fields remain in the cassette unless redacted.
- **Check existing files.** Run `evaltrace doctor cassettes/baseline.json` to look for unmasked matches. The scan leaves the file unchanged.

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

## CI/CD

### GitHub Actions · compare files or directories

For two individual files, use the [Quickstart workflow](#4-connect-github-actions).

Save this as `.github/workflows/evaltrace.yml` in your repository. Check in the baseline and either commit the candidate or generate it in a step before the comparison.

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
      - uses: actions/checkout@v6
      - uses: SubhodeepRoy17/evaltrace@v1.3.1
        id: evaltrace
        with:
          baseline_dir: cassettes/baseline
          candidate_dir: cassettes/candidate
          policy_path: evaltrace.yaml
          evaltrace_version: '1.3.1'
          comment_on_pr: 'true'
          fail_on_regression: 'true'
```

All six inputs are optional. For a single comparison, set both path inputs to JSON files. Two directories select `evaltrace run`, and two files select `evaltrace diff`. A missing default policy uses built-in settings.

**Versioning.** The action reference selects the workflow code. Pin it to a reviewed commit for reproducible builds. The existing `v1.0.0` action tag uses the older file-only interface. The `v1.3.1` action defaults to EvalTrace `1.3.1`. Set `evaltrace_version` to pin the CLI independently. Use `evaltrace_version: 'latest'` only for automatic CLI upgrades.

The [action](action.yml) writes a Markdown job summary and updates one bot comment on same-repository PRs. Fork PRs and jobs without comment permissions still get the summary. Set `comment_on_pr: 'false'` to skip comments and omit the write permission.

The outputs are `steps.evaltrace.outputs.report` (runner file path) and `steps.evaltrace.outputs.status` (`0` pass or `1` regression). Set `fail_on_regression: 'false'` for advisory reports. Missing inputs, mixed path types, and invalid policies still fail the job.

<details>
<summary>Example PR comment · sample booking run</summary>

Generated with the starter policy and `--format markdown` from the [baseline](examples/cassettes/baseline.json) and [candidate](examples/cassettes/candidate.json).

> ## Evaltrace — FAIL
>
> | Added | Removed | Reordered | Argument diffs | Result diffs | Loops | Cost | Latency |
> | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
> | 0 | 0 | 0 | 1 | 0 | 0 | +10.00% | -10.00% |
>
> **Failures**
>
> ```text
> Tool arguments changed in 1 matched call
> ```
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

First contribution? A small reproduction or regression test is a great place to start.

- [CONTRIBUTING.md](CONTRIBUTING.md) · Set up Python or WSL, run `pytest`, and submit a focused pull request.
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) · Read the community standards and reporting process.
- [SECURITY.md](SECURITY.md) · Report redaction bypasses and proxy vulnerabilities privately.

---

**EvalTrace** · [MIT License](LICENSE) · Copyright © 2026 Subhodeep Roy
