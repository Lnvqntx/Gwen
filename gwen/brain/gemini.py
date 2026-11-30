import re
from contextlib import closing
from uuid import uuid4

from .base import BrainError, Message, Text, ToolCall, ToolResult
from .http import sse_events

DEFAULT_MODEL = "gemini-3.5-flash-lite"
API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiBrain:
    def __init__(self, client, api_key, model, notice):
        model = model.removeprefix("models/")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", model):
            raise ValueError("Set GEMINI_MODEL to a Gemini API model ID.")
        self.client = client
        self.url = f"{API_ROOT}/{model}:streamGenerateContent?alt=sse"
        self.headers = {"x-goog-api-key": api_key}
        self.notice = notice

    def generate(self, messages, tools, system, on_text):
        payload = {
            "contents": self._contents(messages),
            "systemInstruction": {"parts": [{"text": system}]},
            "generationConfig": {"maxOutputTokens": 2048},
        }
        if tools:
            payload["tools"] = [{
                "functionDeclarations": [
                    {"name": tool.name, "description": tool.description,
                     "parametersJsonSchema": tool.parameters}
                    for tool in tools
                ],
            }]

        parts, raw_parts = [], []
        remote_ids = {}
        finish_reason = None
        try:
            with closing(sse_events(
                self.client, self.url, headers=self.headers, payload=payload,
                provider="Gemini", notice=self.notice,
            )) as events:
                for event in events:
                    if "error" in event:
                        raise BrainError("Gemini interrupted the response. Please try again.")
                    candidates = event.get("candidates", [])
                    if not candidates:
                        continue
                    candidate = candidates[0]
                    finish_reason = candidate.get("finishReason") or finish_reason
                    for part in candidate.get("content", {}).get("parts", []):
                        raw_parts.append(part)
                        if "functionCall" in part:
                            call = part["functionCall"]
                            remote_id = call.get("id")
                            name = call["name"]
                            arguments = call.get("args", {})
                            if (
                                (remote_id is not None and not isinstance(remote_id, str))
                                or not isinstance(name, str)
                                or not isinstance(arguments, dict)
                            ):
                                raise BrainError("Gemini returned an invalid function call.")
                            call_id = remote_id or uuid4().hex
                            if call_id in remote_ids:
                                raise BrainError("Gemini returned a duplicate function call ID.")
                            parts.append(ToolCall(call_id, name, arguments))
                            remote_ids[call_id] = remote_id
                        elif part.get("text") and not part.get("thought"):
                            text = part["text"]
                            on_text(text)
                            parts.append(Text(text))
        except (KeyError, TypeError, AttributeError, IndexError):
            raise BrainError("Gemini returned an invalid response.") from None

        if not parts or not finish_reason:
            raise BrainError("Gemini returned no complete reply. Please try again.")
        if finish_reason != "STOP" and (
            finish_reason != "MAX_TOKENS" or any(isinstance(part, ToolCall) for part in parts)
        ):
            raise BrainError("Gemini could not finish the reply. Please try again.")

        # Preserve each part, including its thought signature, in its original position.
        return Message("assistant", tuple(parts), (raw_parts, remote_ids))

    @staticmethod
    def _contents(messages):
        contents = []
        remote_ids = {}
        for message in messages:
            if message.role == "assistant" and message.provider_state is not None:
                parts, ids = message.provider_state
                remote_ids.update(ids)
            else:
                parts = []
                for part in message.parts:
                    if isinstance(part, Text):
                        parts.append({"text": part.value})
                    elif isinstance(part, ToolCall):
                        remote_ids[part.id] = part.id
                        parts.append({"functionCall": {
                            "id": part.id, "name": part.name, "args": part.arguments,
                        }})
                    elif isinstance(part, ToolResult):
                        result = {
                            "name": part.call.name,
                            "response": {"error" if part.is_error else "output": part.content},
                        }
                        if remote_id := remote_ids.get(part.call.id):
                            result["id"] = remote_id
                        parts.append({"functionResponse": result})
            role = "model" if message.role == "assistant" else "user"
            contents.append({"role": role, "parts": parts})
        return contents
