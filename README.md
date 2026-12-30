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

[![PyPI version](https://img.shields.io/pypi/v/evaltrace?style=flat-square&logo=pypi&logoColor=white&color=E95420)](https://pypi.org/project/evaltrace/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-0891B2?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![License MIT](https://img.shields.io/badge/License-MIT-E95420?style=flat-square)](LICENSE)
[![MCP Compatible](https://img.shields.io/badge/MCP-Compatible-772953?style=flat-square)](#zero-code-mcp-proxy)
[![Pytest](https://img.shields.io/badge/Pytest-Plugin-0A83CD?style=flat-square&logo=pytest&logoColor=white)](#pytest-native-mode)

**[Quickstart](#quickstart) · [Workspace](#terminal-workspace) · [Python SDK](#python-sdk) · [MCP](#zero-code-mcp-proxy) · [Pytest](#pytest-native-mode) · [Policy](#policy) · [CLI](#terminal-command-reference) · [CI/CD](#cicd) · [Security](#security--privacy-limitations)**

![EvalTrace compares check_stock calls side by side. The SKU changed from A12 to B34 and availability changed from true to false.](https://raw.githubusercontent.com/SubhodeepRoy17/evaltrace/main/docs/workspace-diff.png)

[What's new in v1.5.0](CHANGELOG.md#v150) · [Review a diff](#review-a-diff) · [OpenTelemetry](#opentelemetry) · [Maintain cassettes](#maintain-cassettes) · [Contributing](#contributing)

</div>

## Why EvalTrace?

An agent can return the right answer after calling the wrong tool three times. EvalTrace saves each tool call, its arguments, outcome, and latency in a JSON **cassette**. Replay a cassette to reproduce a run, or compare two recordings to catch a regression.

| Test concern | Live Testing | EvalTrace |
| --- | --- | --- |
| Tool responses | Depend on current service state | Replay saved results and errors |
| Side effects | Each run can repeat writes | Replay skips the traced tool body |
| Failure testing | Wait for a failure or mock the service | Inject seeded faults during Python replay |
| Pull requests | Review logs by hand | Gate changes to calls, results, loops, cost, and latency |

```text
Agent  <-->  @trace / MCP proxy  <-->  Live tools (record)
                      |
                      +-- write on record / read on replay
                      v
                Cassette JSON
                      |
           baseline + candidate
                      v
               Diff + policy  -->  Report  -->  CI exit code
```

## Quickstart

Use Python 3.11+ in a virtual environment. Run these commands in a new project. If you already have an `evaltrace.yaml`, skip `init`.

```bash
pip install evaltrace
evaltrace version
evaltrace init
```

**1. Trace a tool.** Save this as `agent.py`. The print inside the function makes it easy to see when the tool runs.

```python
import sys

from evaltrace import trace


@trace
def lookup(sku: str) -> str:
    print("Running inventory lookup")
    return "in stock"


if __name__ == "__main__":
    print(lookup(sys.argv[1] if len(sys.argv) > 1 else "A12"))
```

**2. Record once and replay offline.** Recording prints both lines. Replay prints only `in stock`. The script still runs, so keep external side effects inside traced tools.

```bash
evaltrace record cassettes/baseline.json agent.py
evaltrace doctor cassettes/baseline.json
evaltrace replay cassettes/baseline.json agent.py
```

**3. Catch a wrong argument.** Pass a different SKU after `--`. The tool returns the same answer, but the starter policy catches the changed request.

```bash
evaltrace record cassettes/candidate.json agent.py -- B34
evaltrace doctor cassettes/candidate.json
evaltrace diff cassettes/baseline.json cassettes/candidate.json
```

```text
Argument diffs
  - lookup #1 /sku  "A12" -> "B34"
```

This example deliberately exits **1**. Use the same comparison in [CI](#cicd) or save a self-contained report with `--format html --output report.html`.

<details>
<summary>Watch the terminal diff catch a regression</summary>

![EvalTrace catches a repeated tool call and exits with code 1](https://raw.githubusercontent.com/SubhodeepRoy17/evaltrace/main/docs/evaltrace-diff.gif)

</details>

## Terminal workspace

Run `evaltrace` in your project directory to open the interactive workspace introduced in **v1.4.0**. It finds recordings under `cassettes/` and `tests/cassettes/`. Type part of a filename to filter, then use ↑ and ↓ to preview latency and errors. Press **Enter** to inspect a run.

<details>
<summary>View the v1.4.0 cassette browser</summary>

![Cassette browser with totals, latency bars and two failed stock checks](https://raw.githubusercontent.com/SubhodeepRoy17/evaltrace/v1.4.0/docs/workspace.png)

</details>

| Shortcut | Action |
| --- | --- |
| F1 or `/help` | Browse commands. Press Tab to complete commands, flags and suggested paths. |
| F2 or `/record` | Enter a script and arguments such as `agent.py A12`, then choose a new JSON file. |
| `/replay` | Pick a cassette, then enter a script and arguments. |
| F3 or `/diff` | Compare two recordings and see the policy verdict and exit code. |
| F4 or `/doctor` | Check a recording for schema errors and sensitive data. |
| `/benchmark` | Pick a baseline to rank the other recordings with `compare-many`. |
| `/refresh` | Rescan recordings after changes on disk. |
| Ctrl+P / Ctrl+N | Recall commands from this session. |
| PgUp / PgDn | Scroll a report. |
| Esc / Ctrl+C | Go back or cancel a running command. |
| Ctrl+D or `/exit` | Close the workspace. |

### Review a diff

In **v1.5.0**, press **F3** and choose the Quickstart baseline, then the candidate. EvalTrace aligns matching calls even when their order changes. Wide terminals show both runs side by side. Narrow terminals stack them. Look for the changed `/sku` in the argument diff and the exit code at the top.

| Key | Show |
| --- | --- |
| **1** | All calls, including additions and removals |
| **2** | Policy failures and the calls that failed |
| **3** | Calls whose error changed |
| **4** | Calls in a detected loop |
| **5** | Baseline and candidate totals if the cassette cost increased |

Press a filter again to clear it. To accept an intentional change, press **a** to review the source and destination, then **y** to promote the candidate. **Enter** or **Esc** cancels. EvalTrace checks both files for changes before replacing the baseline atomically. The copy preserves the original candidate bytes, including any secrets masked on screen.

You can also enter commands with explicit paths inside the workspace.

```text
/stats cassettes
/diff cassettes/baseline.json cassettes/candidate.json --format html --output report.html
```

Run only trusted scripts. Both record and replay execute your Python script with standard input closed. Code outside traced tools still runs live. Use a separate terminal for `evaltrace proxy` and `evaltrace diff --watch`.

**Update notices.** The workspace checks PyPI in the background and caches a successful version lookup for 24 hours. It sends no cassette data and never installs updates. Use `/update` to check again or set `EVALTRACE_NO_UPDATE_CHECK=1` to disable checks. To upgrade, exit and run `python -m pip install --upgrade evaltrace`.

Direct commands and `evaltrace --help` skip the workspace and update check. With CI set or input or output redirected, bare `evaltrace` prints help. Set `NO_COLOR=1` for monochrome output.

## OpenTelemetry

Exchange tool calls with OpenTelemetry using OTLP JSON. Try a round-trip with the Quickstart recording, or start with a trace exported by your instrumented application.

```bash
evaltrace export cassettes/baseline.json --format otel --output spans.json
evaltrace import spans.json --format otel --output cassettes/imported.json
evaltrace doctor cassettes/imported.json
```

Import reads nested `resourceSpans` or flat span arrays in file order. It extracts tool names, arguments, results, error status and duration, then sums reported token usage and cost. Import and export both apply project redaction rules. No OpenTelemetry SDK is required.

Export creates a new trace. Keep the source trace for parent relationships and unrelated spans, and the original cassette for MCP discovery and credential fingerprints. Omitting `--format` on import selects JSONL.

## Maintain cassettes

**Review a batch before replacing baselines.** Start with the two Quickstart recordings. The commands below preview the changes without writing to the baseline.

```bash
mkdir -p suite/baseline suite/candidate
cp cassettes/baseline.json suite/baseline/inventory.json
cp cassettes/candidate.json suite/candidate/inventory.json
evaltrace update-baseline suite/baseline suite/candidate --policy evaltrace.yaml --dry-run
```

```text
New: 0  Updated: 1  Unchanged: 0  Policy-failing: 1
No files written.
```

Remove `--dry-run` to get a confirmation prompt. EvalTrace pairs top-level JSON files by name and grades matched pairs. Approval copies all new and changed candidates, **including policy failures**, with an atomic replacement per file. Baseline-only files stay in place. Use `--yes` to skip the prompt after review.

**Find potentially unused recordings.** Preview is the default. EvalTrace scans test sources and GitHub workflows for references, including pytest fixture names, suite directories and globs. Check for dynamically constructed paths before deleting anything.

```bash
evaltrace prune cassettes --tests-dir tests --dry-run
evaltrace prune cassettes --delete
```

`--delete` asks for confirmation and rechecks the list before removing files.

## Python SDK

Use `record` and `replay` to control the session in Python. Both work with sync and async tools. Await child tasks and join workers before leaving the session. Recording saves completed calls in invocation order and omits calls still in progress at exit.

```python
from agent import lookup
from evaltrace import record, replay

with record("cassettes/sdk.json", metadata={"model": "local", "total_tokens": 24}):
    live = lookup("A12")

with replay("cassettes/sdk.json"):
    assert lookup("A12") == live
```

**Strict replay** checks tool name, sanitized arguments, and call order. Each recorded event can be used once. A rejected call stays pending. If you catch a mismatch, retry the call and consume all outstanding events before leaving the session. Changed, extra, or missing calls raise `CassetteMismatchError`. **Fuzzy replay** permits reordering and ignores `timestamp`, `uuid`, and `request_id` at any depth by default. Both modes enforce [recorded fingerprints](#security--privacy-limitations).

<details>
<summary><strong>Nested tools and thread pools</strong></summary>

EvalTrace records the outermost traced call. If a traced tool calls another traced tool, replay returns the outer result and skips both bodies. Re-record older traces that include both levels because their flat event lists lack parent IDs.

During a session, EvalTrace temporarily wraps `ThreadPoolExecutor.submit` to carry the caller’s EvalTrace context into each job. Overlapping sessions share the hook, and the last session restores the original method. Standard thread pools can be created before the session. Submit work inside the session and wait for it to finish before exiting. Strict replay follows the order in which workers reach traced calls.

Raw threads, process pools, custom executors that bypass `submit`, and references to `submit` saved before entering the session do not get this propagation. Traced calls without an active context can run live. For manually managed threads, run each job in a fresh `contextvars.copy_context()` captured in the submitting thread.

</details>

<details>
<summary><strong>Wrap a registry and switch modes with environment variables</strong></summary>

Save this separate example as `session.py`. Registry keys become tool names. Call through the returned dictionary to trace the tools.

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
EVALTRACE_MODE=record python session.py
EVALTRACE_MODE=replay python session.py
EVALTRACE_MODE=off python session.py
```

- `off` is the default. Both `record` and `replay` require a cassette path. Replay uses strict matching.
- `@trace` accepts a custom name and metadata mapping or synchronous callback. The callback can take zero arguments or the tool arguments. Metadata is captured during recording and excluded from replay matching.

</details>

<details>
<summary><strong>Customize fuzzy matching and compare recordings in Python</strong></summary>

Passing `volatile_keys` replaces the default set. This example reuses the Quickstart baseline and ignores an extra nonce.

```python
from evaltrace import replay, trace
from evaltrace.diff import diff_cassettes, load_policy
from evaltrace.formatters import format_terminal
from evaltrace.schema import load_json


@trace
def lookup(sku: str, nonce: str) -> str:
    raise AssertionError("Unexpected live lookup")


with replay("cassettes/baseline.json", mode="fuzzy", volatile_keys={"nonce"}):
    assert lookup("A12", nonce="req-42") == "in stock"

baseline = load_json("cassettes/baseline.json")
candidate = load_json("cassettes/candidate.json")
report = diff_cassettes(baseline, candidate, policy=load_policy())
print(format_terminal(report))
```

- `record(path, metadata=None, *, policy=None)` yields a `Cassette` and saves it on exit. `replay(path, mode="strict", *, volatile_keys=..., policy=None, fault_rules=None, seed=None)` loads it for playback.
- `load_json(path)` and `save_json(cassette, path)` read and write version `"1.0"` cassettes. The top-level fields are `version`, `metadata`, `events`, and optional `mcp_interactions` for MCP lifecycle exchanges.
- Metadata accepts `model`, `prompt_hash`, `timestamp`, `total_tokens`, and `total_cost_usd`. Supply usage and cost yourself. Both default to zero.
- Each event has `id`, `tool_name`, `args`, `result`, `error`, `latency_ms`, `timestamp`, and optional `metadata` and `args_fingerprint`. Replay restores supported built-in exceptions and uses `RuntimeError` for unknown types.
- `diff_cassettes(baseline, candidate, policy=None)` returns a `DiffReport`. Pass `load_policy()` to read `evaltrace.yaml` explicitly in Python. `format_terminal`, `format_github_markdown`, `format_html`, and `format_json` each accept a report and return a string.

</details>

## Zero-Code MCP Proxy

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

### Remote HTTP and SSE servers

Keep the MCP client on stdio. Use `--url` for a remote upstream and omit it for offline replay. Replace the URL below with your HTTP or HTTPS endpoint. Choose one command per session. Use at most one of `--record` and `--replay`.

```bash
MCP_URL=http://127.0.0.1:8000/mcp
evaltrace proxy --url "$MCP_URL" --record cassettes/remote.json
evaltrace proxy --replay cassettes/remote.json
evaltrace proxy --url "$MCP_URL"
```

The proxy accepts JSON or SSE responses to HTTP POST requests and supports legacy SSE endpoint discovery during initialization. It processes one client request at a time, forwarding progress notifications while awaiting a reply. Servers that require concurrent client requests or background event delivery are outside this mode’s scope.

Both transports use the same cassette format. For legacy recordings, use `evaltrace proxy --url "$MCP_URL" --replay cassettes/remote.json` to forward non-tool messages to the remote server.

Malformed JSON returns `-32700` and invalid JSON-RPC requests return `-32600`. After the last recorded call, additional tool requests receive an error. Replay never falls back to live tool execution.

## Pytest Native Mode

Install pytest alongside EvalTrace. The plugin registers automatically. Request `evaltrace_cassette` in a test such as `tests/test_inventory.py`.

```python
from evaltrace import trace


@trace
def lookup(sku: str) -> str:
    return "in stock"


def test_inventory(evaltrace_cassette):
    assert lookup("A12") == "in stock"
```

```bash
pytest tests/test_inventory.py --evaltrace-mode=record
pytest tests/test_inventory.py --evaltrace-mode=replay
pytest tests/test_inventory.py --evaltrace-mode=off
```

The fixture yields a `Path` under `tests/cassettes/`. Each module or class gets a directory named after its URL-encoded pytest node ID. For this example the file is `tests/cassettes/tests%2Ftest_inventory.py/test_inventory.json`. Running a single test uses the same path as running the whole suite.

Replay is strict. If the scoped file is missing, EvalTrace can read a legacy `tests/cassettes/test_inventory.json` when the selected test name is unambiguous. Re-record colliding tests before selecting them individually. The default mode is `off`. Tests without the fixture are unaffected.

## Policy

The starter policy fails on new or missing tool names, argument or error changes, a third identical call, or cost growth above 20%. Result changes and reordered calls appear in the report and are advisory by default.

| Gate | Starter value | What it measures |
| --- | --- | --- |
| `fail_on_new_tool` / `fail_on_missing_tool` | `true` / `true` | Tool names appearing or disappearing entirely |
| `fail_on_argument_change` | `true` | Changed arguments on matched calls |
| `fail_on_error_change` | `true` | A matched call starts failing, recovers, or changes its recorded error |
| `fail_on_result_change` | `false` | Changed JSON results, including nested objects and arrays |
| `fail_on_reordered_calls` | `false` | Relative order of matched calls, excluding insertions |
| `max_loops` | `2` | Total occurrences of a tool with identical arguments, even across intervening calls |
| `max_cost_increase_pct` | `20.0` | Growth in recorded `total_cost_usd` |
| `max_latency_increase_pct` | `null` | Growth in summed tool latency, disabled by default |

With no policy file or a YAML file that omits `fail_on_argument_change`, argument changes stay advisory for backward compatibility. New `Policy()` instances and `evaltrace init` enable the gate.

<details>
<summary><strong>Advanced evaltrace.yaml policies</strong> · ignored fields, custom masks, thresholds, and faults</summary>

Replace the corresponding settings in `evaltrace.yaml` in your working directory. This example enables result and latency checks while ignoring dynamic IDs.

```yaml
fail_on_result_change: true
max_latency_increase_pct: 10
ignore_fields:
  - args.timestamp
  - metadata.request_id
  - result.request_id
  - result.items.*.id
custom_redaction_patterns:
  - 'corp-[A-Z0-9]{12}'
  - 'employee-\d+'
```

- **Paths** start at `args` or `result`. Unprefixed paths address arguments. The wildcard selects list elements. Ignored arguments affect diff matching, ordering, loop detection, and fuzzy replay. Strict replay checks all arguments. Ignoring a field leaves its value in the file.
- **Thresholds** allow increases up to and including the limit. Any positive value above a zero baseline fails an enabled percentage gate. Supply token counts and costs in recording metadata. EvalTrace does not infer API prices.
- **Redaction** applies built-in masks and custom Python regular expressions. Comparison grades stored values before masking the report. Two different inputs can therefore both appear as `[REDACTED]`. Pass `policy=load_policy()` to apply local rules to Python diff reports.

### Replay fault rules

To test recovery from a temporary failure offline, add a rule to `evaltrace.yaml`. This rule gives the second matched call to `lookup` a 50% chance of timing out. The same seed, ordered rules, and matched call sequence reproduce the same decisions in CI.

```yaml
fault_seed: 42
fault_rules:
  - tool_name: lookup
    error_type: timeout
    message: "Deadline exceeded"
    probability: 0.5
    on_call_index: 1
```

Call indexes start at zero for each tool and follow replay order, including in fuzzy mode. Omit `on_call_index` to target every occurrence. Probability defaults to 1. The first triggered rule consumes the matching call and replaces its saved outcome without changing the file. A retry needs its own recorded call.

In Python, pass dictionaries or `FaultRule` instances to replace the YAML rules. Pass `fault_rules=[]` to disable them. Each session resets its own random generator. The `seed` argument overrides `fault_seed`, which defaults to zero.

```python
from agent import lookup
from evaltrace import FaultRule, RateLimitError, replay

rule = FaultRule(tool_name="lookup", error_type="rate_limit", probability=0.5)
with replay("cassettes/baseline.json", fault_rules=[rule], seed=1):
    try:
        lookup("A12")
    except RateLimitError:
        print("Rate limit handled")
```

Handle timeouts with `TimeoutError`, rate limits with `evaltrace.RateLimitError`, and runtime failures with `RuntimeError`. Catch `evaltrace.InjectedFault` to handle all simulated errors. Rules apply to Python replay, including the script CLI, SDK sessions, and pytest fixture. MCP proxy playback is separate.

</details>

## Terminal Command Reference

<details>
<summary><strong>Expand all commands</strong> · setup, replay, health checks, reports, and exit codes</summary>

These Bash examples use the Quickstart files. Run `evaltrace --no-banner --help` for compact help or append `--help` to any subcommand.

### CI cheat sheet

Prefix each subcommand with `evaltrace`. Invalid CLI arguments generally exit with code `2`.

| Command | Purpose | CI Exit Code |
| --- | --- | --- |
| `evaltrace` · `version` | Open the workspace (help in CI or pipes) or show the installed version | `0` |
| `init` · `init --project` | Create a policy or scaffold a repository | `0` success · `1` setup failed or plain init found a policy |
| `record` · `replay` | Run a Python script with traced tools | `0` success · `1` mismatch · `2` input error · numeric script exit codes propagate |
| `doctor` | Validate schema and scan for leaks | `0` clean or PII warning · `1` secret or validation/read error |
| `redact` | Mask credentials and personal data | `0` success · `2` error |
| `inspect` · `stats` | Inspect calls or summarize usage | `0` success · `2` error |
| `merge` | Combine recordings in order | `0` success · `2` error |
| `diff` | Compare a baseline and candidate | `0` pass · `1` policy failure · `2` error |
| `diff --watch` | Refresh a terminal report on save | `0` on Ctrl+C · `2` startup error |
| `compare-many` | Rank runs against one baseline | `0` all pass · `1` any failure · `2` error |
| `run` | Compare directories by filename | `0` pass · `1` failure or missing pair · `2` error |
| `proxy` | Forward, record, or replay MCP calls | Server exit status or `0` on HTTP or offline client EOF · `2` setup error |
| `update-baseline` · `prune` | Review baseline changes or potential orphans | `0` success or declined · `2` invalid input |
| `import` · `export` | Convert JSONL or OTLP JSON, or generate Mermaid | `0` success · `2` error |
| `pytest --evaltrace-mode=…` | Apply a cassette to a test | pytest exit status |

### Setup and shell completion

```bash
evaltrace
evaltrace version
evaltrace --help
evaltrace --no-banner --help
evaltrace init
evaltrace init --project ./my-agent
evaltrace --show-completion
evaltrace --install-completion
```

Plain `init` writes only `evaltrace.yaml` and exits 1 if it exists. `init --project` creates missing files and preserves existing ones. The target directory defaults to the current directory.

```text
my-agent/
├── evaltrace.yaml
├── cassettes/.gitkeep
└── .github/workflows/evaltrace.yml
```

The generated PR workflow pins EvalTrace to the installed version (for example, `evaltrace==1.5.0`). Update the pin in the workflow when upgrading. Re-running `init --project` preserves existing workflows.

The workflow checks top-level `cassettes/*.json` files with `doctor`, compares matching names against the base branch, and flags removed recordings. It accepts an empty directory. Review and redact traces before committing them.

### Record, replay, and inject faults

```bash
evaltrace record cassettes/run.json agent.py
evaltrace replay cassettes/run.json agent.py
evaltrace replay --mode fuzzy cassettes/run.json agent.py
evaltrace replay cassettes/run.json agent.py --fault-tool lookup --fault-type timeout
```

Successful recording replaces the file atomically. An uncaught failure preserves an existing recording. If the path is new, the recording can still capture the failure. Append `--` followed by script arguments. Replay defaults to `--mode strict`. Leave `EVALTRACE_MODE` unset when the CLI controls a script that also uses `EvalTraceSession`.

The last command intentionally exits 1 on an uncaught timeout. Supply both fault flags together. They replace YAML rules for the run and apply to every matching call. Choose `timeout`, `rate_limit`, or `runtime_error`.

### Validate, redact, and inspect

```bash
evaltrace doctor cassettes/baseline.json
evaltrace doctor --quiet -- cassettes/baseline.json cassettes/candidate.json
evaltrace redact cassettes/baseline.json
evaltrace redact cassettes/baseline.json --policy evaltrace.yaml --output clean.json
evaltrace redact clean.json --in-place
evaltrace inspect cassettes/baseline.json --full
evaltrace stats cassettes/baseline.json
evaltrace stats cassettes/
evaltrace merge cassettes/baseline.json cassettes/candidate.json --output merged.json
```

- `doctor --quiet` prints only warnings or errors. `redact` prints JSON unless you choose `--output` or `--in-place`. Only `redact` accepts a policy override in this group.
- `inspect` scales latency bars to the slowest call. `--full` expands masked previews. `stats` summarizes tool usage, latency, recorded tokens, costs, and loops.
- `merge` requires at least two files. It renumbers events in input order and sums usage. It preserves event payloads and omits MCP discovery exchanges.

### Compare, watch, and rank runs

```bash
base=cassettes/baseline.json
next=cassettes/candidate.json
evaltrace diff "$base" "$next" --policy evaltrace.yaml --format terminal
evaltrace diff "$base" "$next" --format markdown --output report.md
evaltrace diff "$base" "$next" --format html --output report.html
evaltrace diff "$base" "$next" --format json --output report.json
evaltrace diff --watch "$base" "$next" --policy evaltrace.yaml
```

Reports are written even when the policy fails. Choose an output path separate from your input files and policy. JSON reports list tool error changes under `error_diffs`, independently of `result_diffs`. Open `report.html` offline for side-by-side timelines, expandable argument and result changes, and highlighted failures. Watch mode refreshes on changes to either file or the policy. It requires terminal output on stdout. Stop with Ctrl+C.

```bash
mkdir -p suite/baseline suite/candidate
cp cassettes/baseline.json suite/baseline/inventory.json
cp cassettes/candidate.json suite/candidate/inventory.json
evaltrace run suite/baseline suite/candidate --policy evaltrace.yaml
evaltrace run suite/baseline suite/candidate --format json --output suite.json
evaltrace compare-many "$base" "$next" "$base" --format markdown
evaltrace compare-many "$base" "$next" "$base" --policy evaltrace.yaml --format json --output leaderboard.json
```

`run` pairs top-level JSON files by filename. Missing pairs fail the suite. Cost totals use matched pairs. Both `run` and `diff` support terminal, Markdown, HTML, and JSON output.

`compare-many` accepts one baseline followed by one or more candidates. Here the baseline doubles as a control. Passing runs rank first, then cost, summed latency, and path break ties. The best passing run is highlighted. Choose `--format terminal`, `markdown`, or `json`. Any failed candidate makes the command exit 1.

### Baseline updates and cleanup

```bash
evaltrace update-baseline suite/baseline suite/candidate --dry-run
evaltrace update-baseline suite/baseline suite/candidate --policy evaltrace.yaml
evaltrace prune cassettes
```

See [cassette maintenance](#maintain-cassettes) for `--yes`, `--tests-dir` and `--delete`.

### MCP, import, and export

```bash
evaltrace proxy --record cassettes/mcp.json -- python server.py
evaltrace proxy --url http://127.0.0.1:8000/mcp --record cassettes/remote.json
evaltrace proxy --replay cassettes/mcp.json
evaltrace export cassettes/baseline.json --format jsonl --output calls.jsonl
evaltrace import calls.jsonl --output restored.json
evaltrace export restored.json --format otel --output spans.json
evaltrace import spans.json --format otel --output cassettes/tools.json
evaltrace export restored.json --format mermaid --output trace.mmd
```

Run each proxy command separately from an MCP client. See [MCP setup](#zero-code-mcp-proxy) for upstream requirements. Import requires `--output` and defaults to `--format jsonl`. Export accepts `jsonl`, `otel`, or `mermaid` and defaults to stdout. JSONL uses one tool call per line. Both `latency` and `latency_ms` use milliseconds. Run metadata travels in `_evaltrace` on the first line. Keep the original cassette for MCP discovery.

See [OpenTelemetry](#opentelemetry) for supported trace shapes and round-trip limitations.

</details>

## Visualize a trace

From the EvalTrace checkout, run `evaltrace export examples/cassettes/regression.json --format mermaid`. Paste the output into a Mermaid fence in a pull request. The diagram shows repeated calls, status, and latency without printing arguments or results.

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

## CI/CD

Save this as `.github/workflows/evaltrace.yml`. Commit reviewed recordings and the policy, or generate the candidate before the comparison. The example uses the Quickstart paths.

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
      - uses: SubhodeepRoy17/evaltrace@v1.5.0
        id: evaltrace
        with:
          baseline_dir: cassettes/baseline.json
          candidate_dir: cassettes/candidate.json
          policy_path: evaltrace.yaml
          evaltrace_version: '1.5.0'
          comment_on_pr: 'true'
          fail_on_regression: 'true'
```

All six inputs are optional. For a suite, set the path inputs to directories such as `suite/baseline` and `suite/candidate`. Two directories select `evaltrace run`, and two files select `evaltrace diff`. A missing default policy uses built-in settings.

**Versioning.** The action reference selects the workflow code. Pin it to a reviewed commit for reproducible builds. The existing `v1.0.0` action tag uses the older file-only interface. The `v1.5.0` action defaults to EvalTrace `1.5.0`. Set `evaltrace_version` to pin the CLI independently. Use `evaltrace_version: 'latest'` only for automatic CLI upgrades.

The [action](action.yml) writes a Markdown job summary and updates one bot comment on same-repository PRs. Fork PRs and jobs without comment permissions still get the summary. Set `comment_on_pr: 'false'` to skip comments and omit the write permission.

The outputs are `steps.evaltrace.outputs.report` (runner file path) and `steps.evaltrace.outputs.status` (`0` pass or `1` regression). Set `fail_on_regression: 'false'` for advisory reports. Missing inputs, mixed path types, and invalid policies still fail the job.

<details>
<summary><strong>Check staged cassettes with pre-commit</strong></summary>

Add these four lines to `.pre-commit-config.yaml`. If you already have a `repos:` list, append just the repository entry.

```yaml
repos:
  - repo: https://github.com/SubhodeepRoy17/evaltrace
    rev: v1.5.0
    hooks: [{id: evaltrace-doctor}]
```

The [hook manifest](.pre-commit-hooks.yaml) registers `evaltrace-doctor`. Install it in your project using Python 3.11+ and check tracked cassettes once.

```bash
python -m pip install pre-commit
pre-commit install
pre-commit run evaltrace-doctor --all-files
```

On commit, the hook runs `evaltrace doctor --quiet --` with staged JSON paths under any `cassettes/` directory, including nested suites. Clean files produce no diagnostics. Schema errors, unreadable files, invalid policies, and suspected secrets block the commit. Potential personal information produces a warning.

</details>

## Security & Privacy Limitations

Review recordings before sharing them. `evaltrace doctor` flags recognized secrets and warns about potential personal data. Pattern matching can miss sensitive values.

<details>
<summary><strong>Read the security and privacy limitations</strong> · matching, credential fingerprints, and stored results</summary>

**Sanitized matching is the default.** Different credentials can match the same `[REDACTED]` argument. Events without `args_fingerprint`, including legacy recordings, require no key. Legacy files can contain plaintext personal data. Review them before replay or distribution.

**Enable credential checks before recording.** Set `EVALTRACE_FINGERPRINT_KEY` to a random secret from your local or CI secret store. EvalTrace can store an HMAC-SHA-256 digest of masked credential inputs in `args_fingerprint`. Use the same key and redaction rules for replay. Re-record to protect older calls. A fingerprint does not authenticate the whole file or cover every PII mask.

- **Strict replay fails closed.** For each matched event with a fingerprint, a missing, empty, whitespace-only, or incorrect `EVALTRACE_FINGERPRINT_KEY` rejects the call. A changed credential also fails, even if both values appear as `[REDACTED]`. Sync and async Python raise `CassetteMismatchError`. MCP returns a sanitized JSON-RPC error. Verification failures leave the event available for retry without running the tool.
- **Fuzzy replay enforces the same check.** Calls may arrive out of order and nonsecret values such as `request_id` may change. After filtering volatile and ignored fields, EvalTrace selects the first remaining event in recording order with the same tool name and sanitized arguments. It verifies that event using the digest computed **before filtering**, so masked credentials in ignored fields still count. If verification fails, replay stops matching that call and never tries a later candidate.
- **Mismatch diagnostics** omit tool names and arguments throughout replay when a key is configured or any event has a fingerprint. This also applies to unexpected calls after the last recorded event.

**Replayed results can differ from live results.** Python callers receive the original tool result during recording. EvalTrace masks recognized credentials, personal data, and custom pattern matches before storage. Replay returns the saved result, including the masks. Use synthetic inputs if the next step depends on the original value.

**Check files at the boundary.** CLI export sanitizes the cassette. JSONL import, merge, and direct SDK serialization can preserve raw payloads. Use `evaltrace redact` on existing recordings and inspect the output. The phone detector recognizes formatted numbers such as `+91-98765-43210` and `555-0199`. Bare digit strings in free text can be timestamps or IDs. Use a `phone` or `phone_number` field for unformatted numbers.

Report suspected bypasses privately using [SECURITY.md](SECURITY.md).

</details>

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md) for Python and WSL setup. From a local checkout in a virtual environment, run the tests and benchmarks.

```bash
python -m pip install -e '.[dev]'
python -m pytest
python benchmarks/bench_evaltrace.py
python benchmarks/bench_evaltrace.py --sizes 1000 5000 --max-ms-per-1000 1500
```

The [benchmark](benchmarks/README.md) measures recording, replay, comparison, and redacted JSON generation at 100, 1,000, and 5,000 calls by default. It reports throughput, elapsed time, and peak Python memory. The optional budget above exits 1 if any measured EvalTrace stage exceeds 1,500 ms per 1,000 calls.

[Code of conduct](CODE_OF_CONDUCT.md) · [Security policy](SECURITY.md) · [Changelog](CHANGELOG.md) · [MIT License](LICENSE)
