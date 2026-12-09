import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gwen import action_audit, app_policy, hands, phone, phone_safety, task_sessions
from gwen.brain.base import ToolCall
from gwen.tools import registry
from test_hands import PACKAGE, snapshot


class PhoneSafetyTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        phone_safety.local_panic.clear()
        self.addCleanup(phone_safety.local_panic.clear)

    def test_panic_persists_and_blocks_existing_adb_actions(self):
        phone_safety.panic()
        phone_safety.local_panic.clear()  # Simulate another process or restart.
        self.assertTrue(phone_safety.is_panicked())
        with patch("gwen.phone.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "disabled"):
                phone.Phone().run(["shell", "input", "keyevent", "KEYCODE_HOME"])
            run.assert_not_called()
            phone.Phone().run(["devices"])
            run.assert_called_once()
        phone_safety.resume()
        self.assertFalse(phone_safety.is_panicked())

    def test_audit_never_contains_typed_text_or_raw_call_id(self):
        typed = "private typing"
        label = "private screen label"
        # With quiet mode off, the ordinary typing still asks (today's behaviour).
        policy = json.loads(app_policy.defaults_path().read_text())
        policy["quiet_mode"] = False
        app_policy.policy_path().parent.mkdir(mode=0o700, exist_ok=True)
        app_policy.policy_path().write_text(json.dumps(policy))
        plan = hands.Plan(Mock(), snapshot(), "type_text", (), label, False, len(typed))
        confirm = Mock(return_value="n")
        logger = logging.getLogger("test.audit")
        task = task_sessions.task_id.set("task-123")
        try:
            with (
                patch("gwen.hands.observe", return_value=(Mock(), plan.snapshot)),
                patch("gwen.hands.editable_field", return_value=label),
                self.assertLogs(logger) as logs,
            ):
                outcome = registry.execute(ToolCall(typed, "phone_type_text", {"text": typed}), logger, confirm)
                self.assertTrue(outcome.is_error)
        finally:
            task_sessions.task_id.reset(task)
        self.assertNotIn(typed, "\n".join(logs.output))
        data = action_audit.audit_path().read_text()
        # A task step logs its target label (here the text field), never the typed text.
        self.assertNotIn(typed, data)
        entry = json.loads(data)
        self.assertEqual(entry["target_label"], label)
        self.assertEqual(entry["typed_length"], len(typed))
        self.assertEqual(entry["app_package"], PACKAGE)
        self.assertEqual(entry["task_id"], "task-123")
        self.assertEqual(entry["outcome"], "declined")
        self.assertRegex(entry["target_label_ref"], r"^[a-f0-9]{16}$")

    def test_actions_log_rotation(self):
        with patch("gwen.action_audit.MAX_LOG_BYTES", 48):
            action_audit.append({"action": "a" * 24})
            action_audit.append({"action": "b" * 24})
        path = action_audit.audit_path()
        self.assertIn("b" * 24, path.read_text())
        self.assertIn("a" * 24, path.with_suffix(".log.1").read_text())
