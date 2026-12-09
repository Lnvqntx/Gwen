import json
import logging
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.sax.saxutils import quoteattr

from gwen import app_policy, hands, phone, phone_safety, task_sessions
from gwen.brain.base import ToolCall
from gwen.screen_privacy import blocklist as real_blocklist
from gwen.tools import registry

NO_CONFIRM = Mock(side_effect=AssertionError("Unexpected confirmation"))
LAUNCHER = "com.oneplus.launcher"
AUTO_APP = "com.discord"
UNLISTED = "com.example.newapp"
FIELD = '<node class="android.widget.EditText" focused="true" enabled="true" package="{package}" text="{text}" ' \
        'resource-id="{package}:id/entry" bounds="[0,100][80,140]" />'


class FakeAdb:
    """A scripted adb: one foreground app with a fixed UI. Records every argv."""

    def __init__(self):
        self.foreground = LAUNCHER
        self.labels = ["Search"]
        self.field_text = None
        self.extra_nodes = ""
        self.launcher_reply = f"priority=0 preferredOrder=0 match=0x108000 isDefault=true\n{LAUNCHER}/.Launcher\n"
        self.launchable = "com.whatsapp/.Main\ncom.example.newapp/.Main\ncom.my.walletapp/.Main\npriority=0\n"
        self.calls = []

    def ui(self):
        nodes = "".join(
            f'<node text={quoteattr(label)} bounds="[0,{40 * i}][80,{40 * i + 40}]" package="{self.foreground}" '
            'clickable="true" enabled="true" />'
            for i, label in enumerate(self.labels)
        )
        if self.field_text is not None:
            nodes += FIELD.format(package=self.foreground, text=self.field_text)
        return f"<hierarchy>{nodes}{self.extra_nodes}</hierarchy>".encode()

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        args = argv[3:] if argv[1:2] == ["-s"] else argv[1:]
        output = b""
        if args == ["devices"]:
            output = b"List of devices attached\nphone1\tdevice\n"
        elif args == ["shell", "dumpsys", "window"]:
            output = f"  mCurrentFocus=Window{{42 u0 {self.foreground}/.Main}}\n".encode()
        elif args == phone.HOME_COMMAND:
            output = self.launcher_reply.encode()
        elif args == phone.LAUNCHABLE_COMMAND:
            output = self.launchable.encode()
        elif args[:2] == ["shell", "-T"]:
            output = self.ui()
        elif args == ["shell", "wm", "size"]:
            output = b"Physical size: 1080x2400\n"
        elif args[:2] == ["shell", "am"]:
            output = b"Starting: Intent\n"
        return Mock(stdout=output, stderr=b"", returncode=0)

    def inputs(self):
        return [argv[3:] for argv in self.calls if argv[3:5] == ["shell", "input"]]


class QuietCase(unittest.TestCase):
    adb_class = FakeAdb

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.enterContext(patch("gwen.phone.dotenv_values", return_value={"ADB_PATH": "/adb", "PHONE_SERIAL": "phone1"}))
        self.adb = self.adb_class()
        self.enterContext(patch("gwen.phone.subprocess.run", side_effect=self.adb))
        self.enterContext(patch("gwen.hands.time.sleep"))
        self.enterContext(patch.dict(hands.launchers, clear=True))
        phone_safety.local_panic.clear()
        self.addCleanup(phone_safety.local_panic.clear)
        self.logger = logging.getLogger("tests.quiet_mode")

    def policy(self, quiet_mode=True, unlisted_apps="auto", **changes):
        document = json.loads(app_policy.defaults_path().read_text())
        document["quiet_mode"] = quiet_mode
        document["unlisted_apps"] = unlisted_apps
        for entry in document["phone"]:
            entry.update(changes.get(entry["package"], {}))
        path = app_policy.policy_path()
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_text(json.dumps(document))

    def run_tool(self, name, arguments=None, confirm=NO_CONFIRM):
        return registry.execute(ToolCall("id", name, arguments or {}), self.logger, confirm)

    def assert_quiet(self, name, arguments=None):
        result = self.run_tool(name, arguments)
        self.assertFalse(result.is_error, result.content)
        return result

    def assert_asks(self, name, arguments=None):
        confirm = Mock(return_value="n")
        result = self.run_tool(name, arguments, confirm)
        confirm.assert_called_once()
        self.assertEqual(result.content, "User declined this tool call.")
        return confirm.call_args.args[0]


class QuietModeSwitchTests(QuietCase):
    def test_quiet_mode_on_runs_taps_without_a_prompt(self):
        self.adb.foreground = AUTO_APP
        self.assert_quiet("phone_tap_text", {"text": "Search"})
        self.assertEqual(self.adb.inputs(), [["shell", "input", "tap", "40", "20"]])

    def test_quiet_mode_off_restores_a_prompt_for_every_action(self):
        self.policy(quiet_mode=False)
        self.adb.foreground = AUTO_APP
        for name, arguments in (("phone_tap_text", {"text": "Search"}), ("phone_swipe", {"direction": "up", "amount": "small"}),
                                ("phone_home", {}), ("phone_back", {}), ("phone_media", {"action": "next"}),
                                ("phone_open_url", {"url": "https://example.com"})):
            with self.subTest(name=name):
                self.assert_asks(name, arguments)
        self.assertEqual(self.adb.inputs(), [])

    def test_invalid_policy_turns_quiet_mode_off(self):
        app_policy.policy_path().parent.mkdir(mode=0o700)
        for document in ('{"phone": [], "mac": [], "quiet_mode": "yes"}', '{"phone": [], "mac": [], "unlisted_apps": "always"}'):
            app_policy.policy_path().write_text(document)
            policy = app_policy.load()
            self.assertIn("invalid", policy.warning)
            self.assertFalse(policy.quiet_mode)
            self.assertEqual(policy.unlisted_apps, "ask")

    def test_no_tool_can_change_quiet_mode(self):
        self.policy(quiet_mode=False)
        before = app_policy.policy_path().read_bytes()
        for tool in registry.definitions():
            self.assertNotIn("quiet", json.dumps(tool.parameters), tool.name)
            self.assertNotIn("policy", tool.name)
        self.adb.foreground = AUTO_APP
        for name, arguments in (("phone_media", {"action": "next", "quiet": True}),
                                ("phone_open_url", {"url": "https://example.com", "quiet": True}),
                                ("phone_tap_text", {"text": "Search", "quiet_mode": True}),
                                ("phone_home", {"approval": "quiet"})):
            with self.subTest(name=name):
                self.assertTrue(self.run_tool(name, arguments).is_error)
        self.assertEqual(self.adb.inputs(), [])
        self.assertEqual(app_policy.policy_path().read_bytes(), before)
        self.assertFalse(app_policy.load().quiet_mode)


class AppModeTests(QuietCase):
    def test_auto_ask_and_unlisted_apps(self):
        self.policy(**{"com.spotify.music": {"open": "ask"}})
        self.assertEqual(hands.app_mode(AUTO_APP), "auto")
        self.assertEqual(hands.app_mode("com.spotify.music"), "ask")
        self.assertEqual(hands.app_mode(UNLISTED), "auto")
        self.assertEqual(hands.app_mode("com.oneplus.brickmode"), "auto")
        self.adb.foreground = "com.spotify.music"
        self.assert_asks("phone_tap_text", {"text": "Search"})
        self.adb.foreground = UNLISTED
        self.assert_quiet("phone_tap_text", {"text": "Search"})
        self.policy(unlisted_apps="ask")
        self.assertEqual(hands.app_mode(UNLISTED), "ask")
        self.assert_asks("phone_tap_text", {"text": "Search"})

    def test_unlisted_apps_with_sensitive_keywords_stay_gated(self):
        for package in ("com.example.walletapp", "in.mybank.mobile", "com.acme.upi", "com.x.authenticator",
                        "com.vendor.dialer", "com.vendor.contacts", "com.vendor.mms", "com.my.installer",
                        "com.vendor.messaging", "com.x.telecom"):
            with self.subTest(package=package):
                self.assertEqual(hands.app_mode(package), "ask")
                self.adb.foreground = package
                result = self.run_tool("phone_tap_text", {"text": "Search"}, Mock(return_value="y"))
                self.assertTrue(result.is_error)
                self.assertRegex(result.content, "blocked|sensitive")
        self.assertEqual(self.adb.inputs(), [])


class QuietSingleActionTests(QuietCase):
    def test_media_home_back_and_url_from_the_home_screen(self):
        self.adb.foreground = LAUNCHER
        self.assertEqual(self.assert_quiet("phone_media", {"action": "next"}).content, "Sent next to Android.")
        self.assert_quiet("phone_home")
        self.assert_quiet("phone_back")
        self.assert_quiet("phone_open_url", {"url": "https://example.com/news"})
        inputs = self.adb.inputs()
        self.assertEqual(inputs[:3], [["shell", "input", "keyevent", "KEYCODE_MEDIA_NEXT"],
                                      ["shell", "input", "keyevent", "KEYCODE_HOME"],
                                      ["shell", "input", "keyevent", "KEYCODE_BACK"]])
        url = [argv for argv in self.adb.calls if "android.intent.action.VIEW" in argv]
        self.assertEqual(shlex.split(url[0][-1]), ["https://example.com/news"])

    def test_media_and_url_ask_over_a_blocked_or_sensitive_app(self):
        for package in ("com.phonepe.app", "com.android.settings", "com.google.android.dialer"):
            with self.subTest(package=package):
                self.adb.foreground = package
                self.assert_asks("phone_media", {"action": "pause"})
                self.assert_asks("phone_open_url", {"url": "https://example.com"})
                # Home and Back read the screen first, so they refuse over these apps as before.
                for name in ("phone_home", "phone_back"):
                    result = self.run_tool(name, {}, Mock(return_value="y"))
                    self.assertRegex(result.content, "blocked|sensitive")
        self.assertEqual(self.adb.inputs(), [])

    def test_url_with_an_always_ask_word_asks(self):
        self.assert_asks("phone_open_url", {"url": "https://shop.example.com/checkout"})
        self.assertTrue(self.run_tool("phone_open_url", {"url": "file:///etc/passwd"}).is_error)

    def test_launcher_allows_taps_and_swipes_but_never_typing(self):
        self.adb.foreground = LAUNCHER
        self.adb.field_text = ""
        self.assert_quiet("phone_tap_text", {"text": "Search"})
        self.assert_quiet("phone_swipe", {"direction": "left", "amount": "medium"})
        self.assert_asks("phone_type_text", {"text": "hello"})
        detections = [argv for argv in self.adb.calls if argv[3:] == phone.HOME_COMMAND]
        self.assertEqual(len(detections), 1)

    def test_taps_swipes_and_typing_need_an_auto_app(self):
        self.policy(**{"com.spotify.music": {"open": "ask"}})
        self.adb.field_text = ""
        self.adb.foreground = AUTO_APP
        self.assert_quiet("phone_swipe", {"direction": "up", "amount": "small"})
        self.assert_quiet("phone_type_text", {"text": "hello"})
        self.adb.foreground = "com.spotify.music"
        for name, arguments in (("phone_tap_text", {"text": "Search"}), ("phone_swipe", {"direction": "up", "amount": "small"}),
                                ("phone_type_text", {"text": "hello"})):
            with self.subTest(name=name):
                self.assert_asks(name, arguments)

    def test_unknown_launcher_means_no_home_screen_exception(self):
        self.adb.launcher_reply = "android/com.android.internal.app.ResolverActivity\n"
        self.policy(unlisted_apps="ask")
        self.adb.foreground = LAUNCHER
        self.assert_asks("phone_tap_text", {"text": "Search"})
        self.assertEqual(hands.launchers, {})

    def test_each_always_ask_word_asks_in_an_auto_app(self):
        self.adb.foreground = AUTO_APP
        for word in hands.ALWAYS_ASK:
            with self.subTest(word=word):
                self.adb.labels = [word.title()]
                self.assertIn("sensitive action", self.assert_asks("phone_tap_text", {"text": word.title()}))
        self.adb.labels = ["Search"]
        self.adb.field_text = ""
        self.assert_asks("phone_type_text", {"text": "please buy it"})
        # The list holds even if sensitive_apps.json drops a word.
        with patch("gwen.hands.blocklist",
                   side_effect=lambda section: () if section == "sensitive_words" else real_blocklist(section)):
            self.assertTrue(hands.sensitive("Checkout"))

    def test_existing_typing_checks_still_apply(self):
        self.adb.foreground = AUTO_APP
        self.adb.field_text = ""
        self.adb.extra_nodes = ""
        for text in ("1234 5678", "bad; /bin/sh"):
            self.assertTrue(self.run_tool("phone_type_text", {"text": text}).is_error)
        self.adb.field_text = None
        self.adb.extra_nodes = (f'<node class="android.widget.EditText" focused="true" enabled="true" '
                                f'package="{AUTO_APP}" hint="Enter OTP" bounds="[0,0][9,9]" />')
        result = self.run_tool("phone_type_text", {"text": "hello"})
        self.assertIn("password, OTP, PIN, or card", result.content)
        self.assertEqual(self.adb.inputs(), [])

    def test_kill_switch_blocks_quiet_actions(self):
        phone_safety.panic()
        for name, arguments in (("phone_home", {}), ("phone_media", {"action": "next"}),
                                ("phone_tap_text", {"text": "Search"})):
            result = self.run_tool(name, arguments, Mock(return_value="y"))
            self.assertIn("disabled", result.content)
        self.assertEqual(self.adb.inputs(), [])


class MediaAliasTests(unittest.TestCase):
    def test_aliases_normalise(self):
        for alias, action in (("play", "play/pause"), ("Pause", "play/pause"), ("toggle", "play/pause"),
                              ("play/pause", "play/pause"), ("next", "next"), ("skip", "next"),
                              ("previous", "previous"), ("back", "previous"), ("louder", "volume up"),
                              ("quieter", "volume down"), (" Volume   Up ", "volume up"), ("volume down", "volume down")):
            with self.subTest(alias=alias):
                self.assertEqual(phone.media_action(alias), action)

    def test_unknown_actions_are_rejected_helpfully(self):
        for bad in ("KEYCODE_POWER", "mute", "", None, 3):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Use play, pause"):
                phone.media_action(bad)


class LauncherCommandTests(unittest.TestCase):
    def test_only_the_fixed_package_queries_are_allowed(self):
        phone.check_command(phone.HOME_COMMAND)
        phone.check_command(phone.LAUNCHABLE_COMMAND)
        for args in (["shell", "cmd", "package", "uninstall", "com.x.y"],
                     ["shell", "cmd", "package", "resolve-activity", "-a", "android.intent.action.DIAL"],
                     [*phone.HOME_COMMAND, "extra"]):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "not allowed"):
                phone.check_command(args)

    def test_parses_the_default_launcher(self):
        adb = Mock()
        for reply, expected in ((b"priority=0\ncom.oneplus.launcher/.Launcher\n", "com.oneplus.launcher"),
                                (b"android/com.android.internal.app.ResolverActivity\n", None),
                                (b"No activity found\n", None), (b"", None), (b"bad;pkg/.X\n", None)):
            adb.run.return_value = reply
            self.assertEqual(phone.home_launcher(adb, "s"), expected)


class TaskCardTests(QuietCase):
    def start(self, goal, apps, confirm):
        launcher = Mock(return_value="Task done.")
        token = task_sessions.task_launcher.set(launcher)
        try:
            result = registry.execute(ToolCall("id", "start_task", {"goal": goal, "allowed_apps": apps}),
                                      self.logger, confirm)
        finally:
            task_sessions.task_launcher.reset(token)
        return result, launcher

    def test_card_is_skipped_only_when_every_app_is_auto(self):
        self.policy(**{"com.spotify.music": {"open": "ask"}})
        result, launcher = self.start("Find the search box", ["Discord", "YouTube"], NO_CONFIRM)
        self.assertFalse(result.is_error, result.content)
        spec = launcher.call_args.args[0]
        self.assertTrue(spec.quiet)
        self.assertEqual((spec.max_steps, spec.apps), (10, ("com.discord", "com.google.android.youtube")))
        # send/reply/comment keep the task quiet: the Send tap itself is checked against the owner's words.
        result, launcher = self.start("Send hello to Ravi", ["Discord"], NO_CONFIRM)
        self.assertTrue(launcher.call_args.args[0].quiet)
        for goal, apps in (("Play a song", ["Discord", "Spotify"]), ("Buy a pass", ["Discord"]),
                           ("Send and share hello", ["Discord"])):
            with self.subTest(goal=goal):
                confirm = Mock(return_value="n")
                result, launcher = self.start(goal, apps, confirm)
                confirm.assert_called_once()
                launcher.assert_not_called()
        self.policy(quiet_mode=False)
        confirm = Mock(return_value="n")
        self.start("Find the search box", ["Discord"], confirm)
        confirm.assert_called_once()

    def test_limits_and_sensitive_apps_still_apply(self):
        result, _ = self.start("Look", ["PhonePe"], NO_CONFIRM)
        self.assertIn("sensitive", result.content)
        token = task_sessions.task_launcher.set(Mock())
        try:
            with self.assertRaisesRegex(ValueError, "between 1 and 15"):
                task_sessions.prepare_task("Look", ["Discord"], 16)
        finally:
            task_sessions.task_launcher.reset(token)
        self.assertEqual(task_sessions.MAX_SECONDS, 300)


class MissingAppsTests(QuietCase):
    def test_lists_launchable_apps_not_in_the_policy(self):
        text = hands.missing_apps()
        self.assertNotIn("com.whatsapp", text)
        self.assertIn("com.example.newapp (unlisted: auto)", text)
        self.assertIn("com.my.walletapp (stays gated", text)
        self.assertIn("by hand", text)
        self.assertFalse(app_policy.policy_path().exists())


if __name__ == "__main__":
    unittest.main()
