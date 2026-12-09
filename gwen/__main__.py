import argparse
import logging
import sqlite3
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx

from . import app_policy, owner_turn, task_sessions
from .brain.anthropic import AnthropicBrain
from .brain.base import Brain, BrainError, Message, Text, ToolCall
from .brain.gemini import GeminiBrain
from .brain.ollama import OllamaBrain
from .config import Config
from .storage import memory_prompt
from .tool_data import untrusted_data
from .tools import registry

# A stopgap: multi-step phone requests belong in start_task, which has its own step budget.
MAX_TOOL_ROUNDS = 12
SYSTEM_PROMPT = Path(__file__).with_name("persona.md").read_text(encoding="utf-8").strip()


class ToolLogFormatter(logging.Formatter):
    def __init__(self, token):
        super().__init__("%(asctime)s %(message)s")
        self.token = token

    def format(self, record):
        line = super().format(record)
        return line.replace(self.token, "[redacted]") if self.token else line


def tool_logger(token=""):
    logger = logging.getLogger("gwen.tools")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = RotatingFileHandler(
        "gwen-tools.log", maxBytes=256 * 1024, backupCount=1, encoding="utf-8"
    )
    handler.setFormatter(ToolLogFormatter(token))
    logger.addHandler(handler)
    return logger


def run_turn(brain: Brain, history: list[Message], logger, *, on_text=None, confirm=None):
    try:
        system_prompt = SYSTEM_PROMPT + memory_prompt()
    except (sqlite3.Error, OSError):
        logger.info("Stored memory unavailable")
        system_prompt = SYSTEM_PROMPT

    def emit(text):
        # Show a finished piece of Gwen's text in the terminal or hand it to the chat sender.
        text = text.strip()
        if not text:
            return
        if on_text is None:
            print(f"Gwen: {text}", flush=True)
        else:
            on_text(text)
            on_text("\n")

    ask = confirm if confirm is not None else (lambda prompt: input(prompt))
    done, last_error = [], None
    for round_number in range(MAX_TOOL_ROUNDS + 1):
        tools = registry.definitions() if round_number < MAX_TOOL_ROUNDS else []
        streamed = []
        message = brain.generate(history, tools, system_prompt, streamed.append)

        calls = [part for part in message.parts if isinstance(part, ToolCall)]
        if calls and not tools:
            # Say what actually happened, from the tool results, instead of a bare limit message.
            ending = "ran out of steps for this reply"
            if last_error is not None:
                ending += f"; {task_sessions.failure(last_error)}"
            raise BrainError(task_sessions.progress_report(done, ending))
        history.append(message)
        if not calls:
            turn = owner_turn.current()
            lines = []
            if turn is not None:
                # After an owner-worded send, one line names the recipient and the exact text. A quiet
                # task that stopped early reports what it did and why, from its real reasons.
                lines = [f"Sent to {recipient}: {text}" for recipient, text in turn.sent] + turn.reports
            emit("\n".join(lines) if lines else "".join(streamed))
            return

        # Narration before tool calls stays quiet unless one of them asks for approval: auto
        # tools (and policy-approved app opens) just run, and the final reply says what happened.
        narration = ["".join(streamed)]

        def confirm_with_narration(prompt):
            if narration:
                emit(narration.pop())
            return ask(prompt)

        results = tuple(registry.execute(call, logger, confirm=confirm_with_narration) for call in calls)
        for result in results:
            call = result.call
            if result.is_error:
                last_error = result.content
                continue
            last_error = None
            caption = task_sessions.step_caption(call.name, call.arguments, result.content)
            if caption:
                done.append(caption)
        history.append(Message("user", results))


def show_notice(message):
    print(f"Gwen: {message}", file=sys.stderr)


def create_brain(config, client, notice=show_notice) -> Brain:
    if config.provider == "ollama":
        return OllamaBrain(client)
    if config.provider == "anthropic":
        return AnthropicBrain(client, config.api_key, config.model, notice)
    return GeminiBrain(client, config.api_key, config.model, notice)


def main(argv=()):
    parser = argparse.ArgumentParser(prog="python -m gwen")
    parser.add_argument("--discord", action="store_true", help="Use owner-only Discord DMs.")
    args = parser.parse_args(argv)
    try:
        # First run only: copy the bundled defaults. An existing policy is never replaced.
        app_policy.install_defaults()
    except OSError:
        show_notice("Could not create ~/.gwen/app_policy.json. Using the bundled app policy.")
    try:
        config = Config.load()
        with httpx.Client(timeout=60, trust_env=config.provider != "ollama") as client:
            if args.discord:
                try:
                    from .discord_bot import DiscordSettings, run_discord
                except ModuleNotFoundError as exc:
                    if exc.name != "discord":
                        raise
                    raise ValueError("Install Discord support with uv sync --locked --extra discord.") from None
                settings = DiscordSettings.load()
                run_discord(settings, config, client, tool_logger(settings.token), create_brain, run_turn)
                return 0
            logger = tool_logger()
            brain = create_brain(config, client)
            history = []
            print("Gwen is ready. Use /exit or Ctrl-D to quit.")
            while True:
                text = input("You: ").strip()
                if text == "/exit":
                    break
                if not text:
                    continue

                turn_history = [*history, Message("user", (Text("Direct user request:\n" + untrusted_data(text)),))]
                turn = owner_turn.begin(text)
                try:
                    run_turn(brain, turn_history, logger)
                except BrainError as exc:
                    show_notice(str(exc))
                else:
                    history = turn_history
                finally:
                    owner_turn.owner_turn.reset(turn)
    except (ValueError, OSError) as exc:
        show_notice(str(exc))
        return 1
    except (EOFError, KeyboardInterrupt):
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
