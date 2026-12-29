"""Shared policy loading and JSON field normalization."""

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
    fail_on_argument_change: bool = True
    fail_on_error_change: bool = True
    fail_on_result_change: bool = False
    fail_on_reordered_calls: bool = False
    max_cost_increase_pct: float = Field(default=20.0, ge=0)
    max_latency_increase_pct: float | None = Field(default=None, ge=0)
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
    """Keep argument drift advisory for existing YAML without an explicit gate."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if data is None:
        data = {}
    if isinstance(data, dict):
        data.setdefault("fail_on_argument_change", False)
    return Policy.model_validate(data)


def project_policy() -> Policy:
    """Without a policy, preserve the historical advisory argument check."""
    try:
        return load_policy()
    except FileNotFoundError:
        return Policy(fail_on_argument_change=False)


def filter_fields(
    value: JsonValue,
    paths: list[str],
    root: Literal["args", "result"],
    volatile: frozenset[str] = frozenset(),
) -> JsonValue:
    """Unqualified paths address arguments. Lists accept explicit or implicit *."""
    selected = []
    for path in paths:
        scope, dot, rest = path.partition(".")
        if dot and scope in ("args", "result"):
            if scope == root:
                selected.append(tuple(rest.split(".")))
        elif root == "args":
            selected.append(tuple(path.split(".")))

    def visit(node: JsonValue, rules: list[tuple[str, ...]]) -> JsonValue:
        if not rules and not volatile:
            return node
        if isinstance(node, list):
            if ("*",) in rules:
                return []
            children = [rule[1:] if rule[0] == "*" else rule for rule in rules]
            return [visit(item, children) for item in node]
        if isinstance(node, dict):
            return {
                key: visit(item, [rule[1:] for rule in rules if rule[0] == key])
                for key, item in node.items()
                if key not in volatile and (key,) not in rules
            }
        return node

    return visit(value, selected)


def filter_args(
    args: dict[str, JsonValue], paths: list[str], volatile: frozenset[str] = frozenset()
) -> dict[str, JsonValue]:
    return cast(dict[str, JsonValue], filter_fields(args, paths, "args", volatile))
