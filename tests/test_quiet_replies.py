import logging
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from gwen import task_sessions
from gwen.__main__ import SYSTEM_PROMPT, run_turn
from gwen.brain.base import Message, Text, ToolCall, ToolResult
from test_hands import snapshot
from test_quiet_mode import AUTO_APP, NO_CONFIRM, QuietCase


class ScriptedBrain:
    def __init__(self, *replies):
        self.replies = list(replies)

    def generate(self, history, tools, system, on_text):
        parts = self.replies.pop(0)
        for part in parts:
            if isinstance(part, Text):
                on_text(part.value)
        return Message("assistant", tuple(parts))


class QuietReplyTests(QuietCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("gwen.__main__.memory_prompt", return_value=""))
        self.logger = logging.getLogger("tests.quiet_replies")

    def turn(self, *replies, confirm=NO_CONFIRM):
        shown = []
        run_turn(ScriptedBrain(*replies), [Message("user", (Text("Do it."),))], self.logger,
                 on_text=shown.append, confirm=confirm)
        return "".join(shown).strip()

    def test_quiet_phone_actions_forward_no_narration(self):
        self.adb.foreground = AUTO_APP
        shown = self.turn(
            [Text("Sure! I'll use phone_media to pause and then go home."),
             ToolCall("1", "phone_media", {"action": "pause"}), ToolCall("2", "phone_home", {})],
            [Text("Now tapping Search with phone_tap_text."), ToolCall("3", "phone_tap_text", {"text": "Search"})],
            [Text("Paused and searched.")],
        )
        self.assertEqual(shown, "Paused and searched.")
        self.assertEqual(len(self.adb.inputs()), 3)

    def test_approval_request_carries_its_narration_only(self):
        self.adb.foreground = AUTO_APP
        self.adb.labels = ["Search", "Delete"]
        events = []
        shown = []

        def confirm(prompt):
            events.append("".join(shown).strip())
            return "n"

        run_turn(ScriptedBrain(
            [Text("Going home first."), ToolCall("1", "phone_home", {})],
            [Text("Deleting needs your OK."), ToolCall("2", "phone_tap_text", {"text": "Delete"})],
            [Text("Okay, I left it.")],
        ), [Message("user", (Text("Delete it."),))], self.logger, on_text=shown.append, confirm=confirm)
        self.assertEqual(events, ["Deleting needs your OK."])
        self.assertEqual("".join(shown).split("\n"), ["Deleting needs your OK.", "Okay, I left it.", ""])

    def test_errors_reach_the_final_reply(self):
        self.adb.foreground = "com.phonepe.app"
        shown = self.turn(
            [Text("Going home."), ToolCall("1", "phone_home", {})],
            [Text("Phone actions are blocked while PhonePe is open.")],
        )
        self.assertEqual(shown, "Phone actions are blocked while PhonePe is open.")


class QuietTaskTests(unittest.TestCase):
    def run_task(self, quiet):
        manager = task_sessions.TaskManager()
        spec = task_sessions.TaskSpec("Find Search", ("com.discord",), 2, quiet)
        call = ToolCall("call", "phone_back", {})
        registry = Mock()
        registry.definitions.return_value = []
        registry.execute.return_value = ToolResult(call, "ok")
        brain = Mock()
        brain.generate.return_value = Message("assistant", (call,))
        send = Mock()
        states = iter([snapshot("A"), replace(snapshot("B"), digest="b")])

        def observe():
            return Mock(), next(states)

        with patch("gwen.hands.observe", side_effect=observe), patch("gwen.hands.foreground", return_value="com.discord"):
            manager.run(spec, brain, registry, logging.getLogger("tests.task"), Mock(), send)
        return [call.args[0] for call in send.call_args_list]

    def test_quiet_task_sends_only_the_summary(self):
        self.assertEqual(self.run_task(True), ["I went back and went back, then ran out of steps (2/2)."])
        loud = self.run_task(False)
        self.assertEqual(len(loud), 3)
        self.assertTrue(loud[0].startswith("Step 1/2"))

    def test_hard_stops_are_unchanged(self):
        self.assertEqual(task_sessions.MAX_SECONDS, 300)
        task = task_sessions.Task(task_sessions.TaskSpec("x", ("com.discord",), 2, True), deadline=0)
        with self.assertRaisesRegex(ValueError, "time limit"):
            task.check()
        task = task_sessions.Task(task_sessions.TaskSpec("x", ("com.discord",), 2, True))
        with self.assertRaisesRegex(ValueError, "left the approved app"):
            task.check("com.other")


class PersonaTests(unittest.TestCase):
    def test_persona_describes_quiet_mode(self):
        for expected in ("owner's own command is the approval", "Do not narrate first", "Sent to Mukesh",
                         "exact words", "never try to change it"):
            self.assertIn(expected, SYSTEM_PROMPT)
        self.assertNotIn("outside an approved task require a separate confirmation", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
