# Changelog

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
