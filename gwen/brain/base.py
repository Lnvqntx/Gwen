from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class ToolSchema:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class Text:
    value: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    parts: tuple[Text | ToolCall | ToolResult, ...]
    # Adapters may preserve opaque state required for replaying an assistant message.
    provider_state: Any = field(default=None, repr=False, compare=False)


class BrainError(Exception):
    """A provider error safe to display in the terminal."""


class Brain(Protocol):
    def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSchema],
        system: str,
        on_text: Callable[[str], None],
    ) -> Message: ...
