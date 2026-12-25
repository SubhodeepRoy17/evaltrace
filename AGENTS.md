# Working on evaltrace

Evaltrace is a deterministic replay and regression firewall for tool-calling AI
agents. It records tool interactions so later runs can replay the same responses
without calling live tools and flag changes against a baseline.

## Development conventions

- Support Python 3.11 and newer. Use type annotations, built-in generics such as
  `list[str]`, and union syntax such as `str | None`.
- Define trace models with Pydantic v2 and
  `model_config = ConfigDict(strict=True, extra="forbid")`. Use
  `model_validate()` and `model_dump()` for validation and serialization.
- Keep replay deterministic. Avoid dependencies on live services, wall-clock
  time, or unseeded randomness in replay logic and tests.
- Install development dependencies with `pip install -e '.[dev]'` in a virtual
  environment. Run `pytest` before finishing every task and report any failures.

## Planned module responsibilities

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Expose the public package API. |
| `schema.py` | Define and validate traces, tool calls, and results. |
| `recorder.py` | Capture ordered tool calls, responses, and errors. |
| `replayer.py` | Match calls to recorded interactions and return saved outcomes. |
| `diff.py` | Compare runs against baselines and identify regressions. |
| `mcp_proxy.py` | Route Model Context Protocol tool calls through recording or replay. |
| `cli.py` | Define Typer commands and process exit codes. |
| `formatters.py` | Render traces and comparisons for people and automation. |
