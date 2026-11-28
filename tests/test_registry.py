import logging
import unittest
from unittest.mock import Mock

from gwen.registry import Tier, ToolRegistry


class RegistryTests(unittest.TestCase):
    schema = {"type": "object", "properties": {"word": {"type": "string"}}}

    def setUp(self):
        self.registry = ToolRegistry()
        self.logger = logging.getLogger("tests.tools")
        self.function = Mock(return_value="hello")
        self.confirm = Mock(side_effect=AssertionError("Unexpected confirmation"))

    def register(self, tier):
        return self.registry.register(
            name="echo", description="Echo a word.", input_schema=self.schema, tier=tier
        )(self.function)

    def execute_call(self, name="echo"):
        with self.assertLogs(self.logger, level="INFO") as logs:
            result = self.registry.execute(
                "toolu_1", name, {"word": "hello"}, self.logger, self.confirm
            )
        self.assertIn("requested", logs.output[0])
        self.assertIn("finished", logs.output[1])
        self.assertNotIn("hello", "\n".join(logs.output))
        self.assertEqual(result["type"], "tool_result")
        self.assertEqual(result["tool_use_id"], "toolu_1")
        return result

    def test_registration_exposes_api_definition_and_rejects_duplicates(self):
        self.assertIs(self.register(Tier.AUTO), self.function)
        self.assertEqual(self.registry.definitions(), [
            {"name": "echo", "description": "Echo a word.", "input_schema": self.schema}
        ])
        with self.assertRaises(ValueError):
            self.register(Tier.CONFIRM)

    def test_invalid_tier_is_rejected(self):
        with self.assertRaises(ValueError):
            self.register(4)

    def test_auto_runs_without_prompt(self):
        self.register(Tier.AUTO)
        result = self.execute_call()
        self.assertFalse(result["is_error"])
        self.assertEqual(result["content"], "hello")
        self.function.assert_called_once_with(word="hello")
        self.confirm.assert_not_called()

    def test_confirm_runs_on_y(self):
        self.register(Tier.CONFIRM)
        self.confirm.side_effect = None
        self.confirm.return_value = "Y"
        self.assertFalse(self.execute_call()["is_error"])
        self.function.assert_called_once_with(word="hello")
        self.assertIn('"word": "hello"', self.confirm.call_args.args[0])

    def test_confirm_declines_no_empty_or_eof(self):
        self.register(Tier.CONFIRM)
        self.confirm.side_effect = ["n", "", EOFError()]
        for _ in range(3):
            self.assertTrue(self.execute_call()["is_error"])
        self.function.assert_not_called()

    def test_blocked_never_runs_or_prompts(self):
        self.register(Tier.BLOCKED)
        self.assertTrue(self.execute_call()["is_error"])
        self.function.assert_not_called()
        self.confirm.assert_not_called()

    def test_unknown_tool_returns_error(self):
        self.assertTrue(self.execute_call()["is_error"])
        self.confirm.assert_not_called()

    def test_tool_failure_returns_error(self):
        self.register(Tier.AUTO)
        self.function.side_effect = OSError("private details")
        self.assertEqual(self.execute_call()["content"], "Tool execution failed.")
