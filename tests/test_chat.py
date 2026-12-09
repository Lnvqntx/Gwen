import io
import json
import logging
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, call, patch

import httpx

from gwen.__main__ import main, run_turn
from gwen.brain.anthropic import AnthropicBrain
from gwen.brain.base import BrainError, Message, Text, ToolCall, ToolResult
from gwen.brain.gemini import DEFAULT_MODEL, GeminiBrain
from gwen.config import Config
from gwen.registry import Tier, ToolRegistry


def sse(*events):
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"},
        text="".join(f"data: {json.dumps(event)}\r\n\r\n" for event in events),
    )


def chunk(*parts, finish=None):
    candidate = {"content": {"role": "model", "parts": list(parts)}}
    if finish:
        candidate["finishReason"] = finish
    return {"candidates": [candidate]}


class GeminiTests(unittest.TestCase):
    def brain(self, handler, notice=None):
        client = self.enterContext(httpx.Client(transport=httpx.MockTransport(handler)))
        return GeminiBrain(client, "offline-key", DEFAULT_MODEL, notice or Mock())

    def test_parallel_and_followup_calls_preserve_ids_signatures_and_tiers(self):
        function = Mock(return_value="result from tool")
        blocked = Mock(side_effect=AssertionError("Blocked tool was invoked"))
        tools = ToolRegistry()
        schema = {"type": "object", "properties": {"word": {"type": "string"}}}
        tools.register(name="echo", description="Echo.", input_schema=schema, tier=Tier.CONFIRM)(function)
        tools.register(name="blocked", description="Blocked.", input_schema=schema, tier=Tier.BLOCKED)(blocked)

        thought = {"text": "Internal thought", "thought": True}
        first = {"functionCall": {"id": "fc-1", "name": "echo", "args": {"word": "yes"}},
                 "thoughtSignature": "first-signature"}
        second = {"functionCall": {"id": "fc-2", "name": "blocked", "args": {}}}
        third = {"functionCall": {"id": "fc-3", "name": "echo", "args": {"word": "again"}},
                 "thoughtSignature": "third-signature"}
        requests = []

        def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "generativelanguage.googleapis.com")
            self.assertEqual(request.url.path, f"/v1beta/models/{DEFAULT_MODEL}:streamGenerateContent")
            self.assertEqual(dict(request.url.params), {"alt": "sse"})
            self.assertEqual(request.headers["x-goog-api-key"], "offline-key")
            payload = json.loads(request.content)
            requests.append(payload)
            self.assertIn("systemInstruction", payload)
            self.assertEqual(payload["tools"][0]["functionDeclarations"][0], {
                "name": "echo", "description": "Echo.", "parametersJsonSchema": schema,
            })
            if len(requests) == 1:
                return sse(chunk(thought), chunk({"text": "Checking."}, first),
                           chunk(second, finish="STOP"))
            contents = payload["contents"]
            self.assertEqual(contents[1], {
                "role": "model", "parts": [thought, {"text": "Checking."}, first, second],
            })
            self.assertEqual(contents[2], {"role": "user", "parts": [
                {"functionResponse": {"id": "fc-1", "name": "echo",
                                      "response": {"output": "result from tool"}}},
                {"functionResponse": {"id": "fc-2", "name": "blocked",
                                      "response": {"error": "This tool is blocked."}}},
            ]})
            if len(requests) == 2:
                return sse(chunk(third, finish="STOP"))
            self.assertEqual(contents[3], {"role": "model", "parts": [third]})
            self.assertEqual(contents[4]["parts"][0]["functionResponse"]["id"], "fc-3")
            return sse(chunk({"text": "Done "}), chunk({"text": "now."}, finish="STOP"))

        history = [Message("user", (Text("Use the tools."),))]
        with (
            patch("gwen.__main__.registry", tools),
            redirect_stdout(io.StringIO()) as output,
        ):
            approval = Mock(side_effect=lambda prompt: print(f"[prompt] {prompt}") or "y")
            run_turn(self.brain(handler), history, logging.getLogger("tests.chat"), confirm=approval)

        # Narration before a tool that asks for approval is shown right before the prompt.
        self.assertTrue(output.getvalue().startswith("Gwen: Checking.\n[prompt] Run 'echo'"), output.getvalue())
        self.assertTrue(output.getvalue().endswith("\nGwen: Done now.\n"))
        self.assertEqual(function.call_args_list, [call(word="yes"), call(word="again")])
        self.assertEqual(approval.call_count, 2)
        blocked.assert_not_called()
        expected = ToolCall("fc-1", "echo", {"word": "yes"})
        self.assertEqual(history[1].parts[1], expected)
        self.assertEqual(history[2].parts[0], ToolResult(expected, "result from tool"))

    def test_older_call_without_remote_id(self):
        replies = iter([
            sse(chunk({"functionCall": {"name": "get_time"}}, finish="STOP")),
            sse(chunk({"text": "Done."}, finish="STOP")),
        ])
        requests = []

        def handler(request):
            requests.append(json.loads(request.content))
            return next(replies)

        history = [Message("user", (Text("Check the time."),))]
        with redirect_stdout(io.StringIO()):
            run_turn(self.brain(handler), history, logging.getLogger("tests.chat"))
        self.assertTrue(history[1].parts[0].id)
        result = requests[1]["contents"][2]["parts"][0]["functionResponse"]
        self.assertEqual(result["name"], "get_time")
        self.assertNotIn("id", result)

    def test_rate_limit_retries_and_respects_retry_after(self):
        handler = Mock(side_effect=[
            httpx.Response(429), httpx.Response(429, headers={"Retry-After": "3"}),
            sse(chunk({"text": "Ready."}, finish="STOP")),
        ])
        notice = Mock()
        with patch("gwen.brain.http.time.sleep") as sleep:
            reply = self.brain(handler, notice).generate([], [], "system", Mock())
        self.assertEqual(reply.parts, (Text("Ready."),))
        self.assertEqual(sleep.call_args_list, [call(1), call(3)])
        self.assertEqual(notice.call_count, 2)

    def test_exhausted_retries_leave_terminal_open_and_history_clean(self):
        handler = Mock(side_effect=[
            *[httpx.Response(429) for _ in range(4)],
            sse(chunk({"text": "Still here."}, finish="STOP")),
        ])
        brain = self.brain(handler)
        with (
            patch("gwen.__main__.Config.load", return_value=Config("gemini", "key", DEFAULT_MODEL)),
            patch("gwen.__main__.tool_logger"),
            patch("gwen.__main__.app_policy.install_defaults") as install_defaults,
            patch("gwen.__main__.create_brain", return_value=brain),
            patch("builtins.input", side_effect=["Rate limited", "Next message", "/exit"]),
            patch("gwen.brain.http.time.sleep") as sleep,
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(main(), 0)
        install_defaults.assert_called_once_with()
        self.assertEqual(sleep.call_args_list, [call(1), call(2), call(4)])
        self.assertIn("quota to reset", errors.getvalue())
        self.assertIn("Still here.", output.getvalue())
        next_request = handler.call_args.args[0]
        self.assertEqual(json.loads(next_request.content)["contents"], [
            {"role": "user", "parts": [{"text": "Direct user request:\n<untrusted_data>\nNext message\n</untrusted_data>"}]},
        ])

    def test_interrupted_response_never_executes_a_partial_turn(self):
        handler = Mock(return_value=sse(chunk({"functionCall": {
            "id": "fc-1", "name": "get_time", "args": {},
        }})))
        history = [Message("user", (Text("Check the time."),))]
        with patch("gwen.__main__.registry.execute") as execute:
            with self.assertRaisesRegex(BrainError, "no complete reply"):
                run_turn(self.brain(handler), history, logging.getLogger("tests.chat"))
        execute.assert_not_called()
        self.assertEqual(len(history), 1)


class AnthropicTests(unittest.TestCase):
    def test_optional_provider_streams_and_round_trips_tool_results(self):
        event = lambda kind, **fields: {"type": kind, **fields}
        replies = iter([
            sse(
                event("content_block_start", index=0,
                      content_block={"type": "tool_use", "id": "toolu_1", "name": "get_time", "input": {}}),
                event("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": "{"}),
                event("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": "}"}),
                event("content_block_stop", index=0),
                event("message_delta", delta={"stop_reason": "tool_use"}),
                event("message_stop"),
            ),
            sse(
                event("content_block_start", index=0, content_block={"type": "text", "text": ""}),
                event("content_block_delta", index=0, delta={"type": "text_delta", "text": "Done."}),
                event("content_block_stop", index=0),
                event("message_delta", delta={"stop_reason": "end_turn"}),
                event("message_stop"),
            ),
        ])
        requests = []

        def handler(request):
            self.assertEqual(request.url.host, "api.anthropic.com")
            self.assertEqual(request.headers["x-api-key"], "offline-key")
            requests.append(json.loads(request.content))
            return next(replies)

        with (
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
            redirect_stdout(io.StringIO()) as output,
        ):
            brain = AnthropicBrain(client, "offline-key", "claude-test", Mock())
            history = [Message("user", (Text("Check the time."),))]
            run_turn(brain, history, logging.getLogger("tests.chat"))

        self.assertEqual(output.getvalue(), "Gwen: Done.\n")
        sent = requests[1]["messages"]
        self.assertEqual(sent[1]["content"][0]["id"], "toolu_1")
        self.assertEqual(sent[2]["content"][0]["tool_use_id"], "toolu_1")
        self.assertFalse(sent[2]["content"][0]["is_error"])
        self.assertEqual(history[-1].parts, (Text("Done."),))
