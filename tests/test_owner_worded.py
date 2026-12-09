import json
import logging
import shlex
import unittest
from unittest.mock import Mock, patch

from gwen import action_audit, owner_turn
from gwen.__main__ import main, run_turn
from gwen.brain.base import Message, Text, ToolCall
from test_quiet_mode import LAUNCHER, NO_CONFIRM, FakeAdb, QuietCase

WHATSAPP = "com.whatsapp"


class TypingAdb(FakeAdb):
    """Typed text shows up in the focused field, as on a real phone."""

    def __call__(self, argv, **kwargs):
        args = argv[3:] if argv[1:2] == ["-s"] else argv[1:]
        if args[:3] == ["shell", "input", "text"]:
            self.field_text = shlex.split(args[3])[0].replace("%s", " ")
        return super().__call__(argv, **kwargs)


class OwnerWordedCase(QuietCase):
    adb_class = TypingAdb

    def setUp(self):
        super().setUp()
        self.adb.foreground = WHATSAPP
        self.adb.labels = ["Mukesh Kumar", "Ravi", "Send"]
        self.adb.field_text = ""

    def say(self, message):
        token = owner_turn.begin(message)
        self.addCleanup(owner_turn.owner_turn.reset, token)
        return owner_turn.current()

    def tap(self, label, confirm=NO_CONFIRM):
        return self.run_tool("phone_tap_text", {"text": label}, confirm)

    def type(self, text, confirm=NO_CONFIRM):
        return self.run_tool("phone_type_text", {"text": text}, confirm)

    def compose(self, chat, text):
        self.assertFalse(self.tap(chat).is_error)
        self.assertFalse(self.type(text).is_error)

    def send_asks(self):
        confirm = Mock(return_value="n")
        result = self.tap("Send", confirm)
        confirm.assert_called_once()
        self.assertEqual(result.content, "User declined this tool call.")
        self.assertNotIn(["shell", "input", "tap", "40", "100"], self.adb.inputs())

    def send_runs(self):
        result = self.tap("Send")
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(self.adb.inputs()[-1], ["shell", "input", "tap", "40", "100"])


class OwnerWordedSendTests(OwnerWordedCase):
    def test_verbatim_text_and_named_recipient_send_without_a_prompt(self):
        turn = self.say("Tell Mukesh I’m on my way")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.send_runs()
        self.assertEqual(turn.sent, [("Mukesh Kumar", "I'm on my way")])

    def test_match_ignores_case_and_spacing(self):
        self.say("tell mukesh   I'M ON\nMY WAY please")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.send_runs()

    def test_text_mismatch_asks(self):
        self.say("Tell Mukesh I'm on my way")
        self.compose("Mukesh Kumar", "I am on my way")
        self.send_asks()

    def test_composed_text_asks(self):
        turn = self.say("Let Mukesh know I'll be late")
        self.compose("Mukesh Kumar", "Sorry, running late!")
        self.send_asks()
        self.assertEqual(turn.sent, [])

    def test_partial_word_match_is_not_verbatim(self):
        self.say("Tell Mukesh I'm home")
        self.compose("Mukesh Kumar", "I'm ho")
        self.send_asks()

    def test_recipient_mismatch_asks(self):
        self.say("Tell Ravi I'm on my way")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.send_asks()

    def test_vague_recipient_asks(self):
        for message in ("text him I'm on my way", "reply I'm on my way to the latest message",
                        "send I'm on my way on whatsapp"):
            with self.subTest(message=message):
                self.say(message)
                self.compose("Mukesh Kumar", "I'm on my way")
                self.send_asks()

    def test_recipient_from_screen_content_alone_asks(self):
        # The chat is open on screen, but the owner never named anyone.
        self.adb.extra_nodes = (f'<node text="Mukesh" resource-id="{WHATSAPP}:id/conversation_contact_name" '
                                f'package="{WHATSAPP}" bounds="[0,200][80,240]" />')
        self.say("send I'm on my way")
        self.assertFalse(self.type("I'm on my way").is_error)
        self.send_asks()

    def test_open_chat_title_can_name_the_recipient(self):
        self.adb.extra_nodes = (f'<node text="Mukesh" resource-id="{WHATSAPP}:id/conversation_contact_name" '
                                f'package="{WHATSAPP}" bounds="[0,200][80,240]" />')
        turn = self.say("Reply to Mukesh: ok sure")
        self.assertFalse(self.type("ok sure").is_error)
        self.send_runs()
        self.assertEqual(turn.sent, [("Mukesh", "ok sure")])

    def test_typing_owner_words_that_contain_send(self):
        self.say("Tell Mukesh send me the notes")
        self.compose("Mukesh Kumar", "send me the notes")
        self.send_runs()
        self.say("Tell Mukesh send me the notes")
        confirm = Mock(return_value="n")
        self.assertTrue(self.type("send me the files", confirm).is_error)
        confirm.assert_called_once()

    def test_text_must_still_be_in_the_field(self):
        self.say("Tell Mukesh I'm on my way")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.adb.field_text = "something else"
        self.send_asks()

    def test_without_an_owner_message_sends_ask(self):
        self.compose("Mukesh Kumar", "I'm on my way")
        self.send_asks()

    def test_a_new_owner_turn_forgets_earlier_taps_and_typing(self):
        self.say("Tell Mukesh I'm on my way")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.say("Tell Mukesh I'm on my way")
        self.send_asks()

    def test_same_app_is_required(self):
        self.say("Tell Mukesh I'm on my way")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.adb.foreground = "com.discord"
        self.send_asks()

    def test_always_ask_words_win_over_owner_words(self):
        self.adb.labels = ["Mukesh Kumar", "Send and share"]
        self.say("Tell Mukesh I'm on my way and send and share")
        self.compose("Mukesh Kumar", "I'm on my way")
        confirm = Mock(return_value="n")
        self.tap("Send and share", confirm)
        confirm.assert_called_once()

    def test_ask_app_quiet_mode_off_and_launcher_ask(self):
        for setup in (lambda: self.policy(**{WHATSAPP: {"open": "ask"}}), lambda: self.policy(quiet_mode=False)):
            with self.subTest():
                setup()
                self.say("Tell Mukesh I'm on my way")
                self.assertFalse(self.tap("Mukesh Kumar", Mock(return_value="y")).is_error)
                self.assertFalse(self.type("I'm on my way", Mock(return_value="y")).is_error)
                self.send_asks()
        self.policy()
        self.adb.foreground = LAUNCHER
        self.say("Tell Mukesh I'm on my way")
        self.send_asks()

    def test_reply_and_comment_follow_the_same_rule(self):
        for button in ("Reply", "Comment"):
            with self.subTest(button=button):
                self.adb.labels = ["Mukesh Kumar", button]
                self.adb.field_text = ""
                turn = self.say("Tell Mukesh nice photo")
                self.compose("Mukesh Kumar", "nice photo")
                self.assertFalse(self.tap(button).is_error)
                self.assertEqual(turn.sent, [("Mukesh Kumar", "nice photo")])

    def test_audit_has_length_but_never_the_text_or_label(self):
        self.say("Tell Mukesh I'm on my way")
        self.compose("Mukesh Kumar", "I'm on my way")
        self.send_runs()
        data = action_audit.audit_path().read_text()
        for private in ("I'm on my way", "on my way", "Mukesh"):
            self.assertNotIn(private, data)
        entries = [json.loads(line) for line in data.splitlines()]
        self.assertEqual([(e["action"], e["approval"], e["typed_length"]) for e in entries], [
            ("phone_tap_text", "quiet", None), ("phone_type_text", "quiet", 13),
            ("phone_tap_text", "owner_worded", 13),
        ])
        self.assertTrue(all(set(e) == {"timestamp", "task_id", "action", "target_label_ref", "app_package",
                                       "approval", "outcome", "typed_length"} for e in entries))


class ScriptedBrain:
    def __init__(self, *replies):
        self.replies = list(replies)

    def generate(self, history, tools, system, on_text):
        parts = self.replies.pop(0)
        for part in parts:
            if isinstance(part, Text):
                on_text(part.value)
        return Message("assistant", tuple(parts))


class SendReplyTests(OwnerWordedCase):
    def test_after_a_send_one_line_names_recipient_and_exact_text(self):
        self.enterContext(patch("gwen.__main__.memory_prompt", return_value=""))
        self.say("Tell Mukesh I'm on my way")
        brain = ScriptedBrain(
            [Text("Opening the chat with Mukesh now..."), ToolCall("1", "phone_tap_text", {"text": "Mukesh Kumar"})],
            [Text("Typing your message."), ToolCall("2", "phone_type_text", {"text": "I'm on my way"})],
            [Text("Sending it."), ToolCall("3", "phone_tap_text", {"text": "Send"})],
            [Text("All done! I sent Mukesh your message letting him know.")],
        )
        shown = []
        run_turn(brain, [Message("user", (Text("Tell Mukesh I'm on my way"),))], logging.getLogger("tests.send"),
                 on_text=shown.append, confirm=NO_CONFIRM)
        self.assertEqual("".join(shown).strip(), "Sent to Mukesh Kumar: I'm on my way")


class TerminalTurnTests(QuietCase):
    def test_terminal_loop_sets_the_latest_owner_message(self):
        seen = []

        def agent(brain, history, logger, **kwargs):
            seen.append(owner_turn.current().message)

        with (
            patch("gwen.__main__.Config.load", return_value=Mock(provider="ollama")),
            patch("gwen.__main__.create_brain"),
            patch("gwen.__main__.tool_logger"),
            patch("gwen.__main__.run_turn", side_effect=agent),
            patch("builtins.input", side_effect=["text Mukesh hi", "/exit"]),
            patch("builtins.print"),
        ):
            self.assertEqual(main([]), 0)
        self.assertEqual(seen, ["text Mukesh hi"])
        self.assertIsNone(owner_turn.current())


if __name__ == "__main__":
    unittest.main()
