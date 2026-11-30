import unittest
from unittest.mock import patch

from gwen.brain.gemini import DEFAULT_MODEL
from gwen.config import Config


class ConfigTests(unittest.TestCase):
    def test_gemini_is_default_even_with_an_anthropic_key(self):
        with patch("gwen.config.dotenv_values", return_value={
            "GEMINI_API_KEY": "gemini-key", "ANTHROPIC_API_KEY": "anthropic-key",
        }):
            self.assertEqual(Config.load(), Config("gemini", "gemini-key", DEFAULT_MODEL))

    def test_missing_gemini_key_does_not_fall_back_to_paid_provider(self):
        with patch("gwen.config.dotenv_values", return_value={"ANTHROPIC_API_KEY": "anthropic-key"}):
            with self.assertRaisesRegex(ValueError, "GEMINI_API_KEY"):
                Config.load()

    def test_anthropic_requires_explicit_selection_and_key(self):
        values = {"BRAIN_PROVIDER": "anthropic", "ANTHROPIC_MODEL": "claude-test"}
        with patch("gwen.config.dotenv_values", return_value=values):
            with self.assertRaisesRegex(ValueError, "ANTHROPIC_API_KEY"):
                Config.load()
            values["ANTHROPIC_API_KEY"] = "anthropic-key"
            self.assertEqual(Config.load(), Config("anthropic", "anthropic-key", "claude-test"))
