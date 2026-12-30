# Changelog

## v1.5.0

- Compare matched tool calls side by side in the workspace, with stacked rows on narrow screens. Filter policy failures, error changes, loops and cost increases.
- Press `a` to review a baseline replacement and `y` to confirm. Promotion checks both files for changes and replaces the baseline atomically.
- Import nested or flat OpenTelemetry JSON spans and export redacted OTLP JSON with `--format otel`. JSONL remains the default import format.
- Preview and promote batches with `update-baseline`. Find potentially unused recordings with `prune`, which requires `--delete` and confirmation to remove files.

## v1.4.0

- Open a keyboard-driven workspace with `evaltrace` in an interactive terminal. Filter recordings, preview tool latency and errors, and track total calls and cost.
- Guide recording, replay, comparison, and cassette checks with file pickers, command completion, session history, and scrollable reports.
- Show optional PyPI update notices with a 24-hour cache. Set `EVALTRACE_NO_UPDATE_CHECK=1` to disable checks. Direct commands, pipes, and CI keep their existing behavior.

## v1.3.3

- Report changed tool errors in all diff formats, including failures where both results are null. The new `fail_on_error_change` gate defaults to true. Set it to false for advisory reporting.
- Propagate recording and replay sessions through standard thread-pool submissions. Record only outermost traced calls so nested tools replay without orphan events.
- Check for unconsumed calls on normal replay exit even after a caught mismatch. Retry rejected calls before leaving the session.
- Protect input files from output collisions, replace files atomically, and preserve existing recordings when a session fails.
- Scope pytest recordings by module and class. Replay still reads unambiguous legacy files. Re-record older nested traces and same-named tests that shared a file.

## v1.3.2

- Harden HMAC verification in strict and fuzzy replay across sync, async, and MCP calls. Reject invalid keys and changed credentials without consuming the matched event.
- Preserve call order under contention, reset sessions on cancellation, and omit unfinished calls when recording closes.
- Improve MCP protocol negotiation and error handling for malformed JSON-RPC, disconnects, timeouts, and exhausted replay across stdio, Streamable HTTP, and legacy SSE.
- Mask nested secrets and personal data in recordings, tracebacks, and reports. Recognize more formatted phone numbers while preserving timestamps, numeric IDs, and version strings.
- Reuse canonical arguments and repeated redactions during large comparisons. Add loading, diff, doctor, and replay tests for v1.0.0, v1.2.0, and v1.3.0 cassettes.

## v1.3.1

- Fix a credential verification bypass in sync and async Python replay and the MCP proxy. Strict and fuzzy replay now reject fingerprinted calls when the key is missing, blank, or incorrect, or the credential has changed. Legacy events without fingerprints still replay without a key.
- Sanitize verification errors and leave rejected events unconsumed. Fuzzy replay never skips a failed fingerprint check to try a later match.
- Add regression tests for key handling, constant-time digest comparison, error redaction, and prevention of live tool calls across Python, stdio, HTTP, and offline MCP replay.

## v1.3.0

- Replay complete MCP sessions offline over stdio, including `initialize`, `tools/list`, and ordered `tools/call` responses recorded from stdio or HTTP/SSE. Legacy tool-only cassettes still support upstream discovery.
- Gate argument changes, result changes, reordered calls, and total latency growth. Apply nested ignore paths and list wildcards to arguments and results. Existing policies keep advisory argument checks unless explicitly enabled.
- Redact recognized secrets and configured patterns in saved MCP exchanges, mismatch errors, and nested diff entries. Comparisons run before report masking. Optional HMAC checks detect masked credential changes during strict replay.
- Isolate concurrent sessions and synchronize recording and replay across async tasks and threads. Preserve exact cost thresholds when combining recordings.
- Add repeatable record, replay, diff, and JSON benchmarks with optional time budgets and peak memory measurements.
- Expand CI to Linux, Windows, and macOS on Python 3.11–3.13. Exercise the official MCP SDK on Linux over stdio, Streamable HTTP (JSON and SSE), and legacy SSE.

## v1.2.1

- Redact credentials and personal data consistently across reports, CLI diagnostics, replay errors, and MCP error responses.
- Prevent phone detection from masking timestamps, numeric IDs, and metrics.
- Report changes to matched tool results in every diff format. Set `fail_on_result_change: true` to fail CI on changes.
- Add optional HMAC-SHA-256 credential checks with `EVALTRACE_FINGERPRINT_KEY` and document the privacy limits of sanitized matching and replayed results.
- Pin EvalTrace in generated GitHub Actions workflows and the reusable action.
- Expand regression tests for concurrent calls, large cassettes, MCP SDK and transport compatibility, Unicode, cross-platform paths, and terminal color handling.

## v1.2.0

- Connect the stdio MCP proxy to HTTP and SSE servers with `--url`. Replay tool calls locally across transports.
- Inject reproducible timeouts, rate limits, and runtime errors during Python replay using seeded rules or paired CLI flags.
- Check staged cassettes with the `evaltrace-doctor` pre-commit hook and run `doctor --quiet` on multiple files.
- Rank candidates against one baseline with `compare-many` and export the leaderboard as Markdown or JSON.

## v1.1.0

- Added `wrap_tools`, custom trace names, per-call metadata, and environment-driven `EvalTraceSession`.
- Added Python script recording and replay commands and project scaffolding with `init --project`.
- Made the GitHub Action install EvalTrace from PyPI and compare files or directories. Replaced the original action inputs with `baseline_dir`, `candidate_dir`, and `policy_path`.
- Removed example and test data from package builds.

## v1.0.0

- Published the first stable PyPI release with sync and async recording, strict and fuzzy replay, a pytest plugin, and a stdio MCP proxy.
- Added policy checks for tool changes, loops, and cost increases with single-run and batch reports.
- Included cassette inspection, redaction, validation, merging, JSONL conversion, and Mermaid export.
