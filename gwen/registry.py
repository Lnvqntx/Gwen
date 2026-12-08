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
    prepare: Callable | None
    audit: Callable | None
    # Optional predicate on the prepared arguments. Returning exactly True skips the
    # Tier.CONFIRM prompt for that one call (e.g. an app the owner's policy marks "auto").
    skip_confirmation: Callable | None = None


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, *, name, description, input_schema, tier, confirmation_note="", prepare=None, audit=None,
                 skip_confirmation=None):
        tier = Tier(tier)

        def decorate(function):
            if name in self._tools:
                raise ValueError(f"Duplicate tool: {name}")
            if skip_confirmation is not None and prepare is None:
                raise ValueError("skip_confirmation needs a prepare function.")
            self._tools[name] = Tool(name, description, input_schema, function, tier, confirmation_note, prepare, audit,
                                     skip_confirmation)
            return function

        return decorate

    def definitions(self):
        return [
            ToolSchema(tool.name, tool.description, tool.input_schema)
            for tool in self._tools.values()
            if tool.tier != Tier.BLOCKED
        ]

    def execute(self, call: ToolCall, logger: logging.Logger, confirm=input, *, auto_approve=None):
        call_id, name, arguments = call.id, call.name, call.arguments
        tool = self._tools.get(name)
        outcome = "interrupted"
        prepared = None
        log_id = "<omitted>" if tool and tool.audit else call_id
        logger.info("requested id=%r tool=%r tier=%s", log_id, name, tool.tier if tool else "-")
        try:
            if tool is None:
                outcome, content = "unknown", "Unknown tool."
            elif tool.tier == Tier.BLOCKED:
                outcome, content = "blocked", "This tool is blocked."
            else:
                try:
                    prepared, preview = (tool.prepare(**arguments) if tool.prepare else (arguments, ""))
                    delegated = auto_approve is not None and auto_approve(name, prepared)
                    if (
                        not delegated and tool.tier == Tier.CONFIRM and tool.skip_confirmation is not None
                        and tool.skip_confirmation(prepared) is True
                    ):
                        delegated = True
                        logger.info("policy-approved id=%r tool=%r", log_id, name)
                    if (
                        tool.tier == Tier.CONFIRM and not delegated
                        and not self._approved(tool, arguments, confirm, preview)
                    ):
                        outcome, content = "declined", "User declined this tool call."
                    else:
                        content = tool.function(**prepared)
                        outcome = "ok"
                except ValueError as exc:
                    outcome, content = "error", str(exc)
                except Exception:
                    outcome, content = "error", "Tool execution failed."
        finally:
            if tool and tool.audit:
                try:
                    tool.audit(name, arguments, prepared, outcome)
                except OSError:
                    logger.info("Phone action audit unavailable")
            logger.info("finished id=%r tool=%r outcome=%s", log_id, name, outcome)

        return ToolResult(call, content, is_error=outcome != "ok")

    @staticmethod
    def _approved(tool, arguments, confirm, preview=""):
        try:
            details = json.dumps(arguments, ensure_ascii=True)
            prompt = f"Run {tool.name!r} with {details}?"
            if tool.confirmation_note:
                prompt += f" {tool.confirmation_note}"
            if preview:
                prompt += f" {preview}"
            return confirm(f"{prompt} [y/n] ").strip().lower() == "y"
        except EOFError:
            return False
