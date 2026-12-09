import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gwen import action_audit, app_policy, files, hands, phone, task_sessions
from gwen.brain.base import ToolCall
from gwen.registry import Tier, ToolRegistry
from gwen.screen_privacy import check_android, check_mac
from gwen.tools import registry

NO_CONFIRM = Mock(side_effect=AssertionError("Unexpected confirmation"))
DEVICES = b"List of devices attached\nphone1\tdevice\n"


class PolicyCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.path = app_policy.policy_path()
        self.logger = logging.getLogger("tests.app_policy")

    def write_policy(self, document):
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        self.path.write_text(document if isinstance(document, str) else json.dumps(document))

    def custom_policy(self, **changes):
        document = json.loads(app_policy.defaults_path().read_text())
        for entry in document["phone"]:
            entry.update(changes.get(entry["package"], {}))
        return document


class ResolutionTests(PolicyCase):
    def test_names_aliases_and_packages_resolve_case_insensitively(self):
        for query, package in (
            ("WA", "com.whatsapp"), ("whatsapp", "com.whatsapp"), ("yt", "com.google.android.youtube"),
            ("INSTA", "com.instagram.android"), ("alarm", "com.oneplus.deskclock"), ("com.discord", "com.discord"),
            ("Files", "com.oneplus.filemanager"), ("files by google", "com.google.android.apps.nbu.files"),
            ("whats", "com.whatsapp"), ("Google", "com.google.android.googlequicksearchbox"),
        ):
            with self.subTest(query=query):
                self.assertEqual(app_policy.resolve_phone(query).package, package)
        self.assertEqual(app_policy.resolve_mac("chrome").target, "Google Chrome")
        self.assertEqual(app_policy.resolve_mac("WPS").target, "wpsoffice")
        self.assertEqual(app_policy.resolve_mac("zoom").target, "zoom.us")

    def test_ambiguous_names_ask_which_one(self):
        for query in ("HDFC", "galli", "goog"):
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "Which one did you mean"):
                app_policy.resolve_phone(query)
        with self.assertRaisesRegex(ValueError, "HDFC Bank, HDFC Securities"):
            app_policy.resolve_phone("hdfc")

    def test_unknown_apps(self):
        for query in ("com.not.allowed", "Telegram", "", "x" * 121):
            with self.subTest(query=query), self.assertRaises(ValueError):
                app_policy.resolve_phone(query)
        self.assertIsNone(app_policy.resolve_mac("Xcode"))

    def test_legacy_phone_apps_json_is_an_ask_fallback(self):
        self.write_policy({"phone": [], "mac": []})
        entry = app_policy.resolve_phone("WhatsApp")
        self.assertEqual((entry.package, entry.open, entry.auto), ("com.whatsapp", "ask", False))

    def test_bundled_defaults_are_valid_and_unambiguous(self):
        policy = app_policy.bundled()
        self.assertEqual(policy.warning, "")
        for section in (policy.phone, policy.mac):
            keys = [key for entry in section for key in entry.keys]
            self.assertEqual(len(keys), len(set(keys)))
            for entry in section:
                self.assertFalse(entry.sensitive and entry.open == "auto", entry.name)
        groups = app_policy.groups(policy.phone)
        self.assertEqual((len(groups["auto"]), len(groups["ask"]), len(groups["blocked"])), (76, 0, 20))
        self.assertTrue(policy.quiet_mode)
        self.assertEqual(policy.unlisted_apps, "auto")
        for name in ("STT Customer", "GSM Customer", "Gallibite", "Gallibite Rider", "Gallibite Vendor", "OnePlus Store",
                     "OnePlus Community", "Theme Store", "Relax", "Zen Mode", "HeyTap Browser", "HeyTap Cloud",
                     "Opinion Rewards"):
            self.assertTrue(app_policy.match(policy.phone, name).auto, name)
        mac = app_policy.groups(policy.mac)
        self.assertEqual({entry.target for entry in mac["blocked"]},
                         {"Terminal", "System Preferences", "Keychain Access", "Activity Monitor"})


class OpenApprovalTests(PolicyCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("gwen.phone.dotenv_values", return_value={"ADB_PATH": "/adb", "PHONE_SERIAL": "phone1"}))
        # gwen.phone and gwen.mac share the subprocess module, so route by executable.
        self.adb = Mock(side_effect=lambda args, **kwargs: Mock(
            stdout=DEVICES if args[-1] == "devices" else b"Starting", stderr=b"", returncode=0))
        self.mac = Mock(return_value=Mock(stdout=""))
        self.enterContext(patch("subprocess.run", side_effect=lambda args, **kwargs: (
            self.adb if args[0] == "/adb" else self.mac)(args, **kwargs)))

    def run_tool(self, name, arguments, confirm=NO_CONFIRM):
        return registry.execute(ToolCall("call", name, arguments), self.logger, confirm)

    def audit(self):
        return [json.loads(line) for line in action_audit.audit_path().read_text().splitlines()]

    def test_auto_apps_open_without_approval_and_are_logged_and_audited(self):
        with self.assertLogs(self.logger) as logs:
            result = self.run_tool("phone_open_app", {"app": "wa"})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(self.adb.call_args.args[0][-2:], ["-p", "com.whatsapp"])
        self.assertTrue(any("policy-approved" in line for line in logs.output))
        result = self.run_tool("open_app", {"name": "Chrome"})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(self.mac.call_args.args[0], ["/usr/bin/open", "-a", "Google Chrome"])
        self.run_tool("open_app", {"name": "zoom"})
        self.assertEqual(self.mac.call_args.args[0], ["/usr/bin/open", "-a", "zoom.us"])
        entries = self.audit()
        self.assertEqual([(e["action"], e["app"], e["approval"], e["outcome"]) for e in entries[:2]], [
            ("phone_open_app", "com.whatsapp", "auto", "ok"), ("open_app", "Google Chrome", "auto", "ok"),
        ])

    def test_ask_sensitive_and_unknown_apps_require_approval(self):
        self.write_policy(self.custom_policy(**{"com.oneplus.brickmode": {"open": "ask"}}))
        for name, arguments in (
            ("phone_open_app", {"app": "Zen Mode"}), ("phone_open_app", {"app": "PhonePe"}),
            ("open_app", {"name": "Terminal"}), ("open_app", {"name": "Xcode"}),
        ):
            with self.subTest(arguments=arguments):
                confirm = Mock(return_value="n")
                result = self.run_tool(name, arguments, confirm)
                self.assertEqual(result.content, "User declined this tool call.")
                self.assertIn("App policy: ask", confirm.call_args.args[0])
        self.adb.assert_not_called()
        self.mac.assert_not_called()
        self.assertTrue(all(entry["approval"] == "ask" for entry in self.audit()))
        result = self.run_tool("open_app", {"name": "Xcode"}, Mock(return_value="y"))
        self.assertFalse(result.is_error)
        self.assertEqual(self.mac.call_args.args[0], ["/usr/bin/open", "-a", "Xcode"])

    def test_ambiguous_and_unsafe_names_never_reach_a_command(self):
        result = self.run_tool("phone_open_app", {"app": "hdfc"})
        self.assertIn("Which one did you mean", result.content)
        for name in ("Finder.app", "Foo/Bar", "-a"):
            self.assertTrue(self.run_tool("open_app", {"name": name}).is_error)
        self.assertTrue(self.run_tool("phone_open_app", {"app": "com.not.allowed"}).is_error)
        self.adb.assert_not_called()
        self.mac.assert_not_called()

    def test_kill_switch_still_blocks_auto_opens(self):
        from gwen import phone_safety

        self.addCleanup(phone_safety.local_panic.clear)
        phone_safety.panic()
        result = self.run_tool("phone_open_app", {"app": "WhatsApp"})
        self.assertIn("disabled", result.content)
        self.assertFalse(any(call.args[0][-2:] == ["-p", "com.whatsapp"] for call in self.adb.call_args_list))

    def test_model_cannot_forge_an_auto_entry(self):
        result = self.run_tool("phone_open_app", {"app": "Zen Mode", "open": "auto"})
        self.assertTrue(result.is_error)
        self.adb.assert_not_called()

    def test_invalid_file_falls_back_to_ask_for_everything(self):
        for document in ("{not json", json.dumps({"phone": [{"name": "X"}], "mac": []}),
                         json.dumps({"phone": [], "mac": [], "extra": 1}),
                         json.dumps(self.custom_policy(**{"com.whatsapp": {"open": "always"}}))):
            with self.subTest(document=document[:30]):
                self.write_policy(document)
                policy = app_policy.load()
                self.assertIn("invalid", policy.warning)
                self.assertTrue(all(entry.open == "ask" for entry in (*policy.phone, *policy.mac)))
                confirm = Mock(return_value="n")
                self.assertTrue(self.run_tool("phone_open_app", {"app": "WhatsApp"}, confirm).is_error)
                confirm.assert_called_once()
                with self.assertRaisesRegex(ValueError, "sensitive"):
                    check_android("com.android.stk")
        self.adb.assert_not_called()


class SensitiveTests(PolicyCase):
    def test_policy_sensitive_apps_block_describe_read_and_act(self):
        for package in ("com.android.stk", "com.snapwork.hdfc", "com.redteamobile.roaming", "com.oneplus.backuprestore"):
            with self.subTest(package=package):
                with self.assertRaisesRegex(ValueError, "sensitive"):
                    check_android(package)
                with self.assertRaisesRegex(ValueError, "sensitive"):
                    hands.permits_actions(package)
        with self.assertRaisesRegex(ValueError, "sensitive"):
            check_mac("Activity Monitor", "com.apple.ActivityMonitor")
        check_android("com.spotify.music")
        check_mac("Safari", "com.apple.Safari")

    def test_owner_marked_sensitive_app_is_blocked(self):
        self.write_policy(self.custom_policy(**{"com.spotify.music": {"sensitive": True}}))
        with self.assertRaisesRegex(ValueError, "sensitive"):
            check_android("com.spotify.music")
        with self.assertRaisesRegex(ValueError, "sensitive"):
            hands.permits_actions("com.spotify.music")

    def test_read_ui_and_describe_refuse_sensitive_foreground(self):
        focus = b"mCurrentFocus=Window{42 u0 com.android.stk/.Main}"
        with (
            patch("gwen.phone.dotenv_values", return_value={"ADB_PATH": "/adb"}),
            patch("gwen.phone.subprocess.run", side_effect=lambda args, **kw: Mock(
                stdout=DEVICES if args[-1] == "devices" else focus)) as run,
        ):
            for name in ("phone_read_ui", "phone_describe_screen", "phone_screenshot"):
                with self.subTest(name=name):
                    result = registry.execute(ToolCall("id", name, {}), self.logger, Mock(return_value="y"))
                    self.assertIn("sensitive", result.content)
            self.assertFalse(any("screencap" in call.args[0] or "uiautomator" in " ".join(call.args[0])
                                 for call in run.call_args_list))

    def test_task_allowlist_resolves_through_policy_and_refuses_sensitive(self):
        token = task_sessions.task_launcher.set(Mock())
        try:
            prepared, _ = task_sessions.prepare_task("Play music", ["spotify", "YT"])
            self.assertEqual(prepared["spec"].apps, ("com.spotify.music", "com.google.android.youtube"))
            for apps in (["Authy"], ["Spotify", "Phone Manager"], ["Union Bank"]):
                with self.subTest(apps=apps), self.assertRaisesRegex(ValueError, "sensitive"):
                    task_sessions.prepare_task("Look around", apps)
            with self.assertRaisesRegex(ValueError, "Which one"):
                task_sessions.prepare_task("Look around", ["hdfc"])
        finally:
            task_sessions.task_launcher.reset(token)


class PolicyFileTests(PolicyCase):
    def test_first_run_creates_private_copy_and_updates_never_overwrite(self):
        self.assertTrue(app_policy.install_defaults())
        self.assertEqual(self.path.read_bytes(), app_policy.defaults_path().read_bytes())
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        custom = json.dumps(self.custom_policy(**{"com.whatsapp": {"open": "ask"}}))
        self.path.write_text(custom)
        with patch("gwen.app_policy.defaults_path", return_value=self.home / "newer-defaults.json"):
            (self.home / "newer-defaults.json").write_text('{"phone": [], "mac": []}')
            self.assertFalse(app_policy.install_defaults())
        self.assertEqual(self.path.read_text(), custom)
        self.assertEqual(app_policy.resolve_phone("WhatsApp").open, "ask")
        self.path.unlink()
        self.path.symlink_to(self.home / "elsewhere.json")
        self.assertFalse(app_policy.install_defaults())
        self.assertFalse((self.home / "elsewhere.json").exists())
        self.assertIn("invalid", app_policy.load().warning)

    def test_nothing_in_gwen_can_write_the_policy_file(self):
        source = Path(app_policy.__file__).parent
        for path in source.rglob("*.py"):
            text = path.read_text()
            if path.name != "app_policy.py":
                self.assertNotIn("policy_path", text, path.name)
                self.assertNotIn("app_policy.json", text.replace("~/.gwen/app_policy.json", ""), path.name)
            if path.name not in ("app_policy.py", "__main__.py"):
                self.assertNotIn("install_defaults", text, path.name)
        self.assertFalse(any("policy" in name for name in registry._tools))
        app_policy.install_defaults()
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        app_policy.summary()
        app_policy.resolve_phone("wa")
        check_android("com.discord")
        for target in ("../.gwen/app_policy.json", str(self.path), ".gwen/app_policy.json"):
            with self.assertRaises(ValueError):
                files.write_note(target, "{}", overwrite=True)
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)

    def test_summary_groups_apps(self):
        self.write_policy(self.custom_policy(**{"com.oneplus.brickmode": {"open": "ask"}}))
        text = app_policy.summary()
        auto, ask, blocked = (line for line in text.splitlines()[1:4])
        self.assertIn("WhatsApp (WA)", auto)
        self.assertIn("Zen Mode", ask)
        self.assertIn("PhonePe", blocked)
        self.assertNotIn("PhonePe", auto + ask)


class SkipConfirmationTests(unittest.TestCase):
    def test_predicate_must_return_true_and_needs_prepare(self):
        local = ToolRegistry()
        handler = Mock(return_value="ok")
        with self.assertRaises(ValueError):
            local.register(name="x", description="", input_schema={}, tier=Tier.CONFIRM,
                           skip_confirmation=lambda prepared: True)(handler)
        decisions = iter((True, 1, "yes", None, False))
        local.register(name="y", description="", input_schema={}, tier=Tier.CONFIRM,
                       prepare=lambda: ({}, ""), skip_confirmation=lambda prepared: next(decisions))(handler)
        confirm = Mock(return_value="n")
        results = [local.execute(ToolCall("id", "y", {}), logging.getLogger("tests.skip"), confirm) for _ in range(5)]
        self.assertEqual([result.is_error for result in results], [False, True, True, True, True])
        self.assertEqual(confirm.call_count, 4)
