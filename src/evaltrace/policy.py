"""Shared policy loading and argument normalization."""

import re
from pathlib import Path
from typing import Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


class FaultRule(BaseModel):
    """Inject an error on matching calls, indexed from zero per tool."""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    tool_name: str = Field(pattern=r"\S")
    error_type: Literal["timeout", "rate_limit", "runtime_error"]
    message: str = ""
    probability: float = Field(default=1.0, ge=0, le=1)
    on_call_index: int | None = Field(default=None, ge=0)


class Policy(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    fail_on_new_tool: bool = True
    fail_on_missing_tool: bool = True
    fail_on_result_change: bool = False
    max_cost_increase_pct: float = Field(default=20.0, ge=0)
    max_loops: int = Field(default=2, ge=0)
    ignore_fields: list[str] = Field(default_factory=list)
    custom_redaction_patterns: list[str] = Field(default_factory=list)
    fault_rules: list[FaultRule] = Field(default_factory=list)
    fault_seed: int = 0

    @field_validator("ignore_fields")
    @classmethod
    def validate_paths(cls, paths: list[str]) -> list[str]:
        for path in paths:
            if any(not part.strip() for part in path.split(".")):
                raise ValueError("Expected a nonempty dot-separated field path")
        return paths

    @field_validator("custom_redaction_patterns")
    @classmethod
    def validate_patterns(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                if re.compile(pattern).search(""):
                    raise ValueError("Redaction patterns must not match empty strings")
            except (re.error, OverflowError) as exc:
                raise ValueError("Invalid custom redaction pattern") from exc
        return patterns

    @property
    def patterns(self) -> tuple[re.Pattern[str], ...]:
        return tuple(re.compile(pattern) for pattern in self.custom_redaction_patterns)


def load_policy(path: str | Path = "evaltrace.yaml") -> Policy:
    """Load a flat YAML policy. An empty file uses all defaults."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return Policy.model_validate({} if data is None else data)


def project_policy() -> Policy:
    """Use defaults only when the project has no policy file."""
    try:
        return load_policy()
    except FileNotFoundError:
        return Policy()


def filter_args(
    args: dict[str, JsonValue], paths: list[str], volatile: frozenset[str] = frozenset()
) -> dict[str, JsonValue]:
    """Match paths relative to args, traversing lists without consuming a path segment."""
    if not paths and not volatile:
        return args
    excluded = {tuple(path.removeprefix("args.").split(".")) for path in paths}

    def visit(value: JsonValue, prefix: tuple[str, ...]) -> JsonValue:
        if isinstance(value, dict):
            return {
                key: visit(item, (*prefix, key))
                for key, item in value.items()
                if key not in volatile and (*prefix, key) not in excluded
            }
        if isinstance(value, list):
            return [visit(item, prefix) for item in value]
        return value

    return cast(dict[str, JsonValue], visit(args, ()))
