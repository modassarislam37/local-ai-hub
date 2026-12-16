"""Tool framework. Tools validate input, enforce the sandbox, run with a timeout and verify."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from hub.governance.paths import ApprovedDir


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown args from a model are rejected


@dataclass
class ToolContext:
    agent_id: int | None
    task_id: int | None
    directories: list[ApprovedDir]
    allowed_commands: set[str]
    limits: dict[str, Any] = field(default_factory=dict)


class ToolError(Exception):
    """Expected, user-facing tool failure (file not found, etc.)."""


class Tool:
    name: ClassVar[str]
    description: ClassVar[str]
    risk_level: ClassVar[str] = "low"  # low | medium | high
    mutating: ClassVar[bool] = False
    timeout_seconds: ClassVar[float] = 30.0
    Args: ClassVar[type[ToolArgs]]

    def check(self, args: ToolArgs, ctx: ToolContext) -> None:
        """Permission checks that run BEFORE approval and again right before execution.
        Raise PermissionDenied to refuse."""

    async def run(self, args: ToolArgs, ctx: ToolContext) -> dict[str, Any]:
        raise NotImplementedError

    async def verify(self, args: ToolArgs, result: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        """Independently check post-conditions. Default: structural check only."""
        return {"passed": isinstance(result, dict), "checks": ["tool returned a structured result"]}

    @classmethod
    def schema(cls) -> dict[str, Any]:
        return cls.Args.model_json_schema()

    @staticmethod
    def _type_of(v: dict[str, Any]) -> str:
        if "enum" in v:
            return "|".join(json.dumps(e) for e in v["enum"])
        if "const" in v:
            return json.dumps(v["const"])
        if "anyOf" in v:
            opts = [o for o in v["anyOf"] if o.get("type") != "null"]
            return Tool._type_of(opts[0]) if len(opts) == 1 else "|".join(Tool._type_of(o) for o in opts)
        return v.get("type", "object" if "$ref" in v else "any")

    @classmethod
    def prompt_signature(cls) -> str:
        schema = cls.Args.model_json_schema()
        props = schema.get("properties", {})
        req = set(schema.get("required", []))
        args = ", ".join(
            f"{k}{'' if k in req else '?'}: {cls._type_of(v)}"
            + (f" ({v['description']})" if v.get("description") else "")
            for k, v in props.items())
        return f"- {cls.name}({args}) — {cls.description} [risk: {cls.risk_level}]"
