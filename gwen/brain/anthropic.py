import json
from contextlib import closing

from .base import BrainError, Message, Text, ToolCall, ToolResult
from .http import sse_events

DEFAULT_MODEL = "claude-haiku-4-5-20251001"


class AnthropicBrain:
    def __init__(self, client, api_key, model, notice):
        self.client = client
        self.headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        self.model = model
        self.notice = notice

    def generate(self, messages, tools, system, on_text):
        payload = {
            "model": self.model,
            "system": system,
            "messages": [{"role": msg.role, "content": [self._block(p) for p in msg.parts]}
                         for msg in messages],
            "max_tokens": 2048,
            "stream": True,
        }
        if tools:
            payload["tools"] = [
                {"name": tool.name, "description": tool.description,
                 "input_schema": tool.parameters}
                for tool in tools
            ]
        parts, blocks = [], {}
        stopped = False
        stop_reason = None
        try:
            with closing(sse_events(
                self.client, "https://api.anthropic.com/v1/messages",
                headers=self.headers, payload=payload, provider="Anthropic", notice=self.notice,
            )) as events:
                for event in events:
                    match event["type"]:
                        case "content_block_start":
                            block = event["content_block"]
                            blocks[event["index"]] = (block, [])
                            if block["type"] == "text" and block["text"]:
                                on_text(block["text"])
                        case "content_block_delta":
                            delta = event["delta"]
                            if delta["type"] == "text_delta":
                                text = delta["text"]
                                on_text(text)
                                blocks[event["index"]][1].append(text)
                            elif delta["type"] == "input_json_delta":
                                blocks[event["index"]][1].append(delta["partial_json"])
                        case "content_block_stop":
                            block, deltas = blocks.pop(event["index"])
                            if block["type"] == "text":
                                parts.append(Text(block["text"] + "".join(deltas)))
                            elif block["type"] == "tool_use":
                                args = json.loads("".join(deltas)) if deltas else block["input"]
                                call_id, name = block["id"], block["name"]
                                if not isinstance(call_id, str) or not isinstance(name, str) or not isinstance(args, dict):
                                    raise BrainError("Anthropic returned an invalid tool call.")
                                parts.append(ToolCall(call_id, name, args))
                        case "message_delta":
                            stop_reason = event["delta"].get("stop_reason")
                        case "message_stop":
                            stopped = True
                        case "error":
                            raise BrainError("Anthropic interrupted the response. Please try again.")
        except (KeyError, TypeError, AttributeError, ValueError):
            raise BrainError("Anthropic returned an invalid response.") from None

        if not stopped or not parts or (
            stop_reason == "max_tokens" and any(isinstance(part, ToolCall) for part in parts)
        ):
            raise BrainError("Anthropic returned no complete reply. Please try again.")
        return Message("assistant", tuple(parts))

    @staticmethod
    def _block(part):
        if isinstance(part, Text):
            return {"type": "text", "text": part.value}
        if isinstance(part, ToolCall):
            return {"type": "tool_use", "id": part.id, "name": part.name, "input": part.arguments}
        assert isinstance(part, ToolResult)
        return {"type": "tool_result", "tool_use_id": part.call.id,
                "content": part.content, "is_error": part.is_error}
