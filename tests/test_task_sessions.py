import logging
import unittest
import unittest.mock
from dataclasses import FrozenInstanceError, replace
from unittest.mock import Mock, patch

from gwen import hands, task_sessions
from gwen.brain.base import BrainError, Message, ToolCall, ToolResult
from gwen.registry import Tier, ToolRegistry
from test_hands import PACKAGE, snapshot


class TasksTests(unittest.TestCase):
    def setUp(self):
        self.manager = task_sessions.TaskManager()
        self.spec = task_sessions.TaskSpec("Find Search", (PACKAGE,), 10)
        self.state = snapshot("Search")
        self.logger = logging.getLogger("tests.tasks")
        # The approved app is already in front, so the task does not open it.
        self.enterContext(patch("gwen.hands.foreground", return_value=PACKAGE))

    def runner(self, snapshots, *, budget=10, error=None):
        mock_registry = Mock()
        mock_registry.definitions.return_value = []
        call = ToolCall("call", "phone_back", {})
        mock_registry.execute.return_value = ToolResult(call, "ok")
        brain = Mock()
        brain.generate.return_value = Message("assistant", (call,))
        if error is not None:
            brain.generate.side_effect = error
        send = Mock()

        def observe(state):
            hands.permits_actions(state.package)
            return Mock(), state

        with patch("gwen.hands.observe", side_effect=(observe(state) for state in snapshots)):
            output = self.manager.run(replace(self.spec, max_steps=budget), brain, mock_registry,
                                      self.logger, Mock(), send)
        return output, mock_registry, send

    def test_step_budget_loop_and_app_leave(self):
        output, registry, send = self.runner([self.state], budget=1)
        self.assertIn("I went back, then ran out of steps (1/1).", output)
        registry.execute.assert_called_once()
        self.assertIn("Step 1/1", send.call_args_list[0].args[0])
        output, registry, _ = self.runner([self.state] * 3)
        self.assertIn("same screen repeated three times", output)
        self.assertEqual(registry.execute.call_count, 2)
        output, registry, _ = self.runner([replace(self.state, package="com.other")])
        self.assertIn("left the approved app", output)
        registry.execute.assert_not_called()

    def test_stop_deadline_and_rate_limit(self):
        task = task_sessions.Task(self.spec, deadline=0)
        with self.assertRaisesRegex(ValueError, "time limit"):
            task.check()
        self.manager.active = task
        self.assertTrue(self.manager.stop())
        with self.assertRaisesRegex(ValueError, "Stopped by"):
            task.check()
        self.manager.active = None
        output, registry, _ = self.runner([self.state], error=BrainError("Gemini rate limit reached"))
        self.assertIn("paused because Gemini's rate limit", output)
        registry.execute.assert_not_called()
        self.assertIsNone(self.manager.active)

    def test_approved_scope_is_immutable_and_preview_is_complete(self):
        token = task_sessions.task_launcher.set(Mock())
        try:
            prepared, preview = task_sessions.prepare_task("Read a label", ["Discord"])
        finally:
            task_sessions.task_launcher.reset(token)
        spec = prepared["spec"]
        self.assertEqual(spec.apps, (PACKAGE,))
        with self.assertRaises(FrozenInstanceError):
            spec.goal = "changed"
        for expected in (PACKAGE, "10", "5 minutes", "send", "scrolling"):
            self.assertIn(expected, preview)

    def test_sensitive_action_requires_confirm_even_when_delegated(self):
        registry = ToolRegistry()
        handler = Mock(return_value="ok")
        confirm = Mock(return_value="n")
        state = snapshot("Send")
        plan = hands.Plan(Mock(), state, "tap_text", ("tap", "2", "3"), "Send", True)
        prepared = Mock(return_value=({"plan": plan}, 'Exact element: "Send"'))
        registry.register(name="phone_tap_text", description="Tap", input_schema={},
                          tier=Tier.CONFIRM, prepare=prepared)(handler)
        call = ToolCall("id", "phone_tap_text", {"text": "Send"})
        result = registry.execute(call, self.logger, confirm, auto_approve=task_sessions.can_delegate)
        self.assertTrue(result.is_error)
        self.assertIn('"text": "Send"', confirm.call_args.args[0])
        self.assertIn('Exact element: "Send"', confirm.call_args.args[0])
        handler.assert_not_called()
        prepared.return_value = ({"plan": replace(plan, sensitive=False)}, "")
        self.assertFalse(registry.execute(call, self.logger, confirm, auto_approve=task_sessions.can_delegate).is_error)
        self.assertEqual(confirm.call_count, 1)
        handler.assert_called_once()

    def test_stop_invalidates_a_task_approval_before_launch(self):
        generation = self.manager.generation
        self.manager.stop()
        with self.assertRaisesRegex(ValueError, "owner stopped"):
            self.manager.run(self.spec, Mock(), Mock(), self.logger, Mock(), Mock(),
                             generation=generation)

    def test_redacted_nonempty_ui_does_not_offer_vision(self):
        from gwen.tools import registry

        private = snapshot(field='<node password="true" />')
        brain = Mock()
        brain.generate.return_value = Message("assistant", ())
        with patch("gwen.hands.observe", return_value=(Mock(), private)):
            self.manager.run(self.spec, brain, registry, self.logger, Mock(), Mock())
        schemas = brain.generate.call_args.args[1]
        self.assertNotIn("phone_describe_screen", {tool.name for tool in schemas})


class TaskTypingTests(unittest.TestCase):
    FIELD = f'<node class="android.widget.EditText" focused="true" enabled="true" package="{PACKAGE}" {{}} />'

    def setUp(self):
        import tempfile
        from pathlib import Path

        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.enterContext(patch("gwen.hands.time.sleep"))
        self.logger = logging.getLogger("tests.task_typing")

    def type_in_task(self, current, observed=None, text="hello there", confirm=None):
        from gwen.tools import registry

        task = task_sessions.Task(task_sessions.TaskSpec("Type a note", (PACKAGE,), 5))
        phone = Mock()
        phone.foreground.return_value = PACKAGE
        confirm = confirm or Mock(side_effect=AssertionError("Unexpected confirmation"))
        tokens = (
            (hands.task_guard, hands.task_guard.set(task.check)),
            (hands.step_snapshot, hands.step_snapshot.set(observed or current)),
        )
        try:
            with (
                patch("gwen.hands.observe", return_value=(phone, current)),
                patch("gwen.phone_eyes.read_snapshot", return_value=current),
            ):
                result = registry.execute(ToolCall("id", "phone_type_text", {"text": text}), self.logger,
                                          confirm, auto_approve=task_sessions.can_delegate)
        finally:
            for variable, token in reversed(tokens):
                variable.reset(token)
        return result, phone

    def test_focused_ordinary_field_types_without_extra_approval(self):
        result, phone = self.type_in_task(snapshot(field=self.FIELD.format("")))
        self.assertFalse(result.is_error, result.content)
        typed = [call for call in phone.run.call_args_list if call.args[0][:2] == ["shell", "input"]]
        self.assertEqual(typed, [unittest.mock.call(["shell", "input", "text", "hello%sthere"], serial="serial")])

    def test_changed_screen_digest_is_rejected(self):
        current = snapshot(field=self.FIELD.format(""))
        result, phone = self.type_in_task(current, observed=replace(current, digest="observed-earlier"))
        self.assertTrue(result.is_error)
        self.assertIn("screen changed", result.content)
        phone.run.assert_not_called()

    def test_password_otp_and_pin_fields_are_refused(self):
        for attribute in ('password="true"', 'hint="Enter OTP"', 'resource-id="com.discord:id/pin_entry"',
                          'content-desc="Enter PIN"'):
            with self.subTest(attribute=attribute):
                result, phone = self.type_in_task(snapshot(field=self.FIELD.format(attribute)))
                self.assertTrue(result.is_error)
                self.assertIn("password, OTP, PIN, or card", result.content)
                phone.run.assert_not_called()

    def test_sensitive_typed_text_asks_instead_of_failing(self):
        confirm = Mock(return_value="n")
        result, phone = self.type_in_task(snapshot(field=self.FIELD.format("")), text="send it", confirm=confirm)
        self.assertEqual(result.content, "User declined this tool call.")
        confirm.assert_called_once()
        self.assertFalse(any(call.args[0][:2] == ["shell", "input"] for call in phone.run.call_args_list))

    def test_editable_field_fails_closed_without_the_current_snapshot(self):
        current = snapshot(field=self.FIELD.format(""))
        token = hands.step_snapshot.set(current)
        try:
            with self.assertRaisesRegex(ValueError, "screen changed"):
                hands.editable_field(current.root, PACKAGE)
            self.assertEqual(hands.editable_field(current.root, PACKAGE, current), "text field")
        finally:
            hands.step_snapshot.reset(token)
