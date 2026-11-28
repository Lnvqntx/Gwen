import io
import logging
import unittest
from contextlib import nullcontext, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock

from anthropic.types import ToolUseBlock

from gwen.__main__ import run_turn


class ChatTests(unittest.TestCase):
    def test_streams_text_and_sends_tool_result_with_history(self):
        call = ToolUseBlock(type="tool_use", id="toolu_1", name="get_time", input={})
        text = SimpleNamespace(type="text", text="The time is ready.")
        first = SimpleNamespace(
            text_stream=iter(["Checking."]),
            get_final_message=lambda: SimpleNamespace(content=[call]),
        )
        second = SimpleNamespace(
            text_stream=iter(["The time ", "is ready."]),
            get_final_message=lambda: SimpleNamespace(content=[text]),
        )
        requests = []

        def stream(**options):
            requests.append(list(options["messages"]))
            return nullcontext(first if len(requests) == 1 else second)

        client = Mock()
        client.messages.stream.side_effect = stream
        history = [{"role": "user", "content": "What time is it?"}]
        with redirect_stdout(io.StringIO()) as output:
            run_turn(client, "test-model", history, logging.getLogger("tests.chat"))

        self.assertEqual(output.getvalue(), "Gwen: Checking.\nGwen: The time is ready.\n")
        self.assertEqual(requests[1][1], {"role": "assistant", "content": [call]})
        self.assertEqual(requests[1][2]["role"], "user")
        result, = requests[1][2]["content"]
        self.assertEqual(result["tool_use_id"], "toolu_1")
        self.assertFalse(result["is_error"])
        self.assertEqual(history[-1], {"role": "assistant", "content": [text]})
