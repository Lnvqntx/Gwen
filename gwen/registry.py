import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from .brain.base import ToolCall, ToolResult, ToolSchema


class Tier(IntEnum):
    AUTO = 1
    CONFIRM = 2
    BLOCKED = 3


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    function: Callable[..., str]
    tier: Tier
    confirmation_note: str


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, *, name, description, input_schema, tier, confirmation_note=""):
        tier = Tier(tier)

        def decorate(function):
            if name in self._tools:
                raise ValueError(f"Duplicate tool: {name}")
            self._tools[name] = Tool(name, description, input_schema, function, tier, confirmation_note)
            return function

        return decorate

    def definitions(self):
        return [
            ToolSchema(tool.name, tool.description, tool.input_schema)
            for tool in self._tools.values()
        ]

    def execute(self, call: ToolCall, logger: logging.Logger, confirm=input):
        call_id, name, arguments = call.id, call.name, call.arguments
        tool = self._tools.get(name)
        outcome = "interrupted"
        logger.info("requested id=%r tool=%r tier=%s", call_id, name, tool.tier if tool else "-")
        try:
            if tool is None:
                outcome, content = "unknown", "Unknown tool."
            elif tool.tier == Tier.BLOCKED:
                outcome, content = "blocked", "This tool is blocked."
            elif tool.tier == Tier.CONFIRM and not self._approved(tool, arguments, confirm):
                outcome, content = "declined", "User declined this tool call."
            else:
                try:
                    content = tool.function(**arguments)
                    outcome = "ok"
                except ValueError as exc:
                    outcome, content = "error", str(exc)
                except Exception:
                    outcome, content = "error", "Tool execution failed."
        finally:
            logger.info("finished id=%r tool=%r outcome=%s", call_id, name, outcome)

        return ToolResult(call, content, is_error=outcome != "ok")

    @staticmethod
    def _approved(tool, arguments, confirm):
        try:
            details = json.dumps(arguments, ensure_ascii=True)
            prompt = f"Run {tool.name!r} with {details}?"
            if tool.confirmation_note:
                prompt += f" {tool.confirmation_note}"
            return confirm(f"{prompt} [y/n] ").strip().lower() == "y"
        except EOFError:
            return False
