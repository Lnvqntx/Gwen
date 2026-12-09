"""Quiet UI reads, multi-step phone requests through start_task, limit reports and per-step audit."""
import json
import logging
import shlex
from unittest.mock import Mock, patch

from gwen import action_audit, owner_turn, task_sessions
from gwen.__main__ import MAX_TOOL_ROUNDS, SYSTEM_PROMPT, run_turn
from gwen.brain.base import BrainError, Message, Text, ToolCall
from gwen.tools import registry
from test_quiet_mode import AUTO_APP, LAUNCHER, NO_CONFIRM, UNLISTED, FakeAdb, QuietCase

WHATSAPP = "com.whatsapp"


class ScriptedBrain:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.tools = []

    def generate(self, history, tools, system, on_text):
        self.tools.append({tool.name for tool in tools})
        parts = self.replies.pop(0)
        for part in parts:
            if isinstance(part, Text):
                on_text(part.value)
        return Message("assistant", tuple(parts))


class LoopBrain:
    """Calls the same tool every round, as a model that never finishes would."""

    def __init__(self, *calls):
        self.calls = list(calls)

    def generate(self, history, tools, system, on_text):
        on_text("Working on it...")
        return Message("assistant", (self.calls.pop(0) if len(self.calls) > 1 else self.calls[0],))


class ReadUiTests(QuietCase):
    def read(self, confirm=NO_CONFIRM):
        return self.run_tool("phone_read_ui", {}, confirm)

    def test_auto_and_unlisted_apps_read_without_a_prompt(self):
        for package in (AUTO_APP, UNLISTED, LAUNCHER):
            with self.subTest(package=package):
                self.adb.foreground = package
                result = self.read()
                self.assertFalse(result.is_error, result.content)
                self.assertIn('"text":"Search"', result.content)

    def test_redaction_is_unchanged(self):
        self.adb.foreground = AUTO_APP
        self.adb.extra_nodes = (
            f'<node text="secret" password="true" package="{AUTO_APP}" bounds="[0,300][80,340]" />'
            f'<node text="Card 4111 1111 1111 1111" package="{AUTO_APP}" bounds="[0,340][80,380]" />'
            f'<node text="Code 482913" package="{AUTO_APP}" bounds="[0,380][80,420]" />'
        )
        result = self.read()
        self.assertFalse(result.is_error, result.content)
        for private in ("secret", "4111", "482913"):
            self.assertNotIn(private, result.content)

    def test_ask_apps_gated_unlisted_apps_and_quiet_mode_off_still_ask(self):
        self.policy(**{AUTO_APP: {"open": "ask"}})
        self.adb.foreground = AUTO_APP
        self.assertIn("may include private information", self.assert_asks("phone_read_ui"))
        self.policy()
        self.adb.foreground = "com.example.messaging"  # unlisted, but matches a blocked keyword
        self.assert_asks("phone_read_ui")
        self.policy(quiet_mode=False)
        self.adb.foreground = AUTO_APP
        self.assert_asks("phone_read_ui")

    def test_sensitive_apps_are_refused_as_before(self):
        for package in ("com.phonepe.app", "com.my.walletapp"):
            with self.subTest(package=package):
                self.adb.foreground = package
                result = self.read()
                self.assertTrue(result.is_error)
                self.assertIn("sensitive Android app", result.content)

    def test_foreground_change_after_prepare_is_refused(self):
        self.adb.foreground = AUTO_APP
        real = self.adb.ui

        def switch():
            self.adb.foreground = UNLISTED
            return real()

        self.adb.ui = switch
        result = self.read()
        self.assertTrue(result.is_error)
        self.assertIn("foreground app changed", result.content)


class WhatsAppAdb(FakeAdb):
    """A small WhatsApp: Search, a contact search, a chat with a Send button."""

    def __init__(self):
        super().__init__()
        self.labels = ["WhatsApp"]
        self.contacts = ["Mukesh Kumar", "Ravi"]
        self.chat = None
        self.sent = []

    def __call__(self, argv, **kwargs):
        args = argv[3:] if argv[1:2] == ["-s"] else argv[1:]
        if args[:2] == ["shell", "am"] and WHATSAPP in args:
            self.foreground, self.labels, self.field_text, self.chat = WHATSAPP, ["Search"], None, None
        elif args[:3] == ["shell", "input", "tap"]:
            label = self.labels[(int(args[4]) - 20) // 40]
            if label == "Search":
                self.field_text = ""
            elif label == "Send":
                self.sent.append((self.chat, self.field_text))
                self.field_text = ""
            elif label in self.contacts:
                self.chat, self.labels, self.field_text = label, ["Send"], ""
        elif args[:3] == ["shell", "input", "text"]:
            self.field_text = shlex.split(args[3])[0].replace("%s", " ")
            if self.chat is None:
                query = self.field_text.casefold()
                self.labels = ["Search", *(name for name in self.contacts if query in name.casefold())]
        return super().__call__(argv, **kwargs)


class SendFlowTests(QuietCase):
    adb_class = WhatsAppAdb

    def setUp(self):
        super().setUp()
        self.enterContext(patch("gwen.__main__.memory_prompt", return_value=""))
        self.send = Mock()

    def run_request(self, message, task_steps, confirm=NO_CONFIRM):
        token = owner_turn.begin(message)
        self.addCleanup(owner_turn.owner_turn.reset, token)
        task_brain = ScriptedBrain(*task_steps)
        manager = task_sessions.TaskManager()
        launcher = task_sessions.task_launcher.set(
            lambda spec: manager.run(spec, task_brain, registry, self.logger, confirm, self.send))
        self.addCleanup(task_sessions.task_launcher.reset, launcher)
        chat = ScriptedBrain(
            [Text("I'll send that now."),
             ToolCall("1", "start_task", {"goal": "Send hi to Mukesh on WhatsApp", "allowed_apps": ["WhatsApp"]})],
            [Text("Done! I sent your message to Mukesh.")],
        )
        shown = []
        run_turn(chat, [Message("user", (Text(message),))], self.logger, on_text=shown.append, confirm=confirm)
        return "".join(shown).strip(), task_brain

    @staticmethod
    def steps(contact, text="hi"):
        return (
            [ToolCall("t1", "phone_tap_text", {"text": "Search"})],
            [ToolCall("t2", "phone_type_text", {"text": "Mukesh"})],
            [ToolCall("t3", "phone_tap_text", {"text": contact})],
            [ToolCall("t4", "phone_type_text", {"text": text})],
            [ToolCall("t5", "phone_tap_text", {"text": "Send"})],
            [Text("Sent.")],
        )

    def test_send_hi_runs_every_step_with_no_popups_and_one_line(self):
        shown, task_brain = self.run_request("send hi to Mukesh", self.steps("Mukesh Kumar"))
        # "Mukesh" is only part of the contact label "Mukesh Kumar": a whole-word match is enough.
        self.assertEqual(shown, "Sent to Mukesh Kumar: hi")
        self.assertEqual(self.adb.sent, [("Mukesh Kumar", "hi")])
        self.send.assert_not_called()
        self.assertEqual(task_brain.replies, [])

    def test_a_label_that_only_starts_with_the_name_asks_before_sending(self):
        self.adb.contacts = ["Mukeshwar Rao"]
        confirm = Mock(return_value="n")
        shown, _ = self.run_request("send hi to Mukesh", self.steps("Mukeshwar Rao"), confirm)
        confirm.assert_called_once()
        self.assertIn("'phone_tap_text'", confirm.call_args.args[0])
        self.assertEqual(self.adb.sent, [])
        self.assertEqual(shown, 'I opened WhatsApp, tapped "Search", typed 6 characters, tapped "Mukeshwar Rao" '
                                "and typed 2 characters, then the last step failed: user declined this tool call.")

    def test_two_matching_results_ask_which_one(self):
        self.adb.contacts = ["Mukesh Kumar", "Mukesh Patel"]
        shown, _ = self.run_request("send hi to Mukesh", self.steps("Mukesh Kumar"))
        self.assertEqual(shown, 'I opened WhatsApp, tapped "Search" and typed 6 characters, then the last step '
                                'failed: more than one result matches "Mukesh". Which one did you mean?')
        self.assertEqual(self.adb.chat, None)
        self.assertEqual(self.adb.sent, [])
        self.send.assert_not_called()

    def test_ambiguity_is_also_checked_outside_a_task(self):
        self.adb.foreground, self.adb.labels = WHATSAPP, ["Mukesh Kumar", "Mukesh Patel", "Ravi"]
        token = owner_turn.begin("send hi to Mukesh")
        self.addCleanup(owner_turn.owner_turn.reset, token)
        result = self.run_tool("phone_tap_text", {"text": "Mukesh Patel"})
        self.assertTrue(result.is_error)
        self.assertIn("Which one did you mean?", result.content)
        self.assertIn("<untrusted_data>", result.content)
        self.assertFalse(self.run_tool("phone_tap_text", {"text": "Ravi"}).is_error)

    def test_audit_logs_each_step_without_typed_text(self):
        self.run_request("send hi to Mukesh", self.steps("Mukesh Kumar"))
        entries = [json.loads(line) for line in action_audit.audit_path().read_text().splitlines()]
        steps = [entry for entry in entries if entry["task_id"]]
        self.assertEqual(len({entry["task_id"] for entry in steps}), 1)
        self.assertEqual([(entry["action"], entry.get("target_label", entry.get("app")), entry["outcome"])
                          for entry in steps], [
            ("phone_open_app", WHATSAPP, "ok"),
            ("phone_tap_text", "Search", "ok"),
            ("phone_type_text", f"{WHATSAPP}:id/entry", "ok"),
            # The result label contains the typed search text, so only a marker is logged.
            ("phone_tap_text", "[typed text]", "ok"),
            ("phone_type_text", f"{WHATSAPP}:id/entry", "ok"),
            ("phone_tap_text", "Send", "ok"),
        ])
        data = action_audit.audit_path().read_text()
        self.assertNotIn("Mukesh", data)
        self.assertNotIn('"hi"', data)


class LimitReportTests(QuietCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("gwen.__main__.memory_prompt", return_value=""))

    def test_tool_limit_reports_what_was_done_and_the_last_error(self):
        self.assertEqual(MAX_TOOL_ROUNDS, 12)
        self.adb.foreground = AUTO_APP
        brain = LoopBrain(ToolCall("1", "phone_tap_text", {"text": "Search"}),
                          ToolCall("2", "phone_tap_text", {"text": "Missing"}))
        with self.assertRaises(BrainError) as raised:
            run_turn(brain, [Message("user", (Text("Do it."),))], self.logger, on_text=lambda text: None,
                     confirm=NO_CONFIRM)
        message = str(raised.exception)
        self.assertTrue(message.startswith('I tapped "Search", then ran out of steps for this reply; the last step '
                                           "failed: no unique clickable match. Which element should Gwen use?"),
                        message)
        self.assertNotIn("shorter request", message)
        self.assertNotIn("<untrusted_data>", message)

    def test_quiet_task_out_of_steps_reports_once_in_the_reply(self):
        self.adb.foreground = AUTO_APP
        self.adb.labels = ["Search", "Next"]
        token = owner_turn.begin("look around discord")
        self.addCleanup(owner_turn.owner_turn.reset, token)
        task_brain = ScriptedBrain([ToolCall("t1", "phone_tap_text", {"text": "Search"})],
                                   [ToolCall("t2", "phone_swipe", {"direction": "up", "amount": "small"})])
        send = Mock()
        manager = task_sessions.TaskManager()
        launcher = task_sessions.task_launcher.set(
            lambda spec: manager.run(spec, task_brain, registry, self.logger, NO_CONFIRM, send))
        self.addCleanup(task_sessions.task_launcher.reset, launcher)
        shown = []
        chat = ScriptedBrain(
            [ToolCall("1", "start_task", {"goal": "Look around", "allowed_apps": ["Discord"], "max_steps": 2})],
            [Text("Try a shorter request.")],
        )
        # The fake screen never changes, so the second step is also the second sighting of the same screen.
        run_turn(chat, [Message("user", (Text("look around discord"),))], self.logger, on_text=shown.append,
                 confirm=NO_CONFIRM)
        self.assertEqual("".join(shown).strip(), 'I tapped "Search" and swiped, then ran out of steps (2/2).')
        send.assert_not_called()

    def test_stop_and_open_failures_use_the_real_reason(self):
        self.assertEqual(task_sessions.progress_report(["opened WhatsApp"], "stopped by the owner"),
                         "I opened WhatsApp, then stopped by the owner.")
        self.assertEqual(task_sessions.failure("ADB is missing. Set ADB_PATH."),
                         "the last step failed: ADB is missing. Set ADB_PATH")
        self.assertEqual(task_sessions.progress_report([], task_sessions.failure("Could not open X: offline.")),
                         "Nothing was done on the phone: the last step failed: could not open X: offline.")


class PersonaTests(QuietCase):
    def test_persona_routes_multi_step_requests_through_start_task(self):
        for expected in ("more than two phone actions", "start_task", "texting someone",
                         "I opened WhatsApp and searched, then ran out of steps", "phone_read_ui"):
            self.assertIn(expected, SYSTEM_PROMPT)
        self.assertNotIn("Use start_task only for an explicitly requested", SYSTEM_PROMPT)
