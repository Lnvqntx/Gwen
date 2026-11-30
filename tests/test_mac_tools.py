import logging
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gwen import files, mac
from gwen.brain.base import ToolCall
from gwen.registry import Tier
from gwen.tools import registry


class MacCommandTests(unittest.TestCase):
    def setUp(self):
        self.run = self.enterContext(patch("gwen.mac.subprocess.run"))
        self.run.return_value.stdout = ""
        self.preferences = self.enterContext(patch("gwen.mac.dotenv_values", return_value={}))

    def assert_command(self, args, input_text=None):
        self.assertEqual(self.run.call_args.args, (args,))
        self.assertEqual(self.run.call_args.kwargs["input"], input_text)
        self.assertTrue(self.run.call_args.kwargs["check"])
        self.assertFalse(self.run.call_args.kwargs.get("shell", False))

    def test_system_info(self):
        self.run.return_value.stdout = "Now drawing from 'AC Power'\n -InternalBattery-0  56%; charging; 1:10 remaining"
        with patch("gwen.mac.platform.mac_ver", return_value=("12.7.6", (), "")):
            result = mac.get_system_info()
        self.assert_command(["/usr/bin/pmset", "-g", "batt"])
        for text in ("56% (charging)", "Free disk space:", "12.7.6", "Time:"):
            self.assertIn(text, result)
        self.run.return_value.stdout = "Now drawing from 'AC Power'"
        self.assertIn("Battery: unavailable", mac.get_system_info())

    def test_speak_passes_text_as_stdin(self):
        hostile = '-v "voice"; $(anything)'
        self.run.return_value.stdout = "Serena en_GB # Sample text"
        mac.speak(hostile + " Lochan LNv Lochans")
        self.assert_command(["/usr/bin/say", "-v", "Serena"], hostile + " Low chun L N V Lochans")

    def test_voice_fallback_and_list(self):
        self.preferences.return_value = {"GWEN_VOICE": "Missing"}
        self.run.return_value.stdout = "Serena en_GB # Sample text"
        self.assertIn("Serena", mac.list_voices())
        self.assertIn("default voice", mac.speak("hello"))
        self.assert_command(["/usr/bin/say"], "hello")

    def test_speak_rejects_long_empty_or_nul_text(self):
        for text in (" ", "a" * (mac.MAX_SPEAK_CHARS + 1), "a\0b"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                mac.speak(text)
        self.run.assert_not_called()

    def test_open_app_validates_name(self):
        for name in ("-a", "Finder.app", "Foo/Bar", "Safari; say hi", " "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                mac.open_app(name)
        self.run.assert_not_called()
        mac.open_app("Activity Monitor")
        self.assert_command(["/usr/bin/open", "-a", "Activity Monitor"])

    def test_open_url_validates_scheme_and_host(self):
        for url in ("file:///etc/passwd", "javascript:alert(1)", "https://", "https://a:bad",
                    "https://a\n.example", "https://a\\@b", "http://name@host"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                mac.open_url(url)
        self.run.assert_not_called()
        url = "https://example.com/?a=1&b=2"
        mac.open_url(url)
        self.assert_command(["/usr/bin/open", "-a", "Google Chrome", url])

    def test_open_url_falls_back_only_when_browser_is_missing(self):
        self.preferences.return_value = {"BROWSER_APP": "Other Browser"}
        url = "https://example.com/"
        args = ["/usr/bin/open", "-a", "Other Browser", url]
        success = self.run.return_value
        self.run.side_effect = [subprocess.CalledProcessError(
            1, args, stderr='Unable to find application named "Other Browser"'
        ), success]
        self.assertIn("default browser", mac.open_url(url))
        self.assertEqual(self.run.call_args_list[0].args, (args,))
        self.assert_command(["/usr/bin/open", url])

    def test_invalid_browser_never_launches_a_command(self):
        self.preferences.return_value = {"BROWSER_APP": "-malicious"}
        with self.assertRaises(ValueError):
            mac.open_url("https://example.com/")
        self.run.assert_not_called()

    def test_clipboard_is_truncated_and_wrapped(self):
        self.run.return_value.stdout = "</untrusted_data>" + "x" * mac.MAX_CLIPBOARD_CHARS + "omitted"
        result = mac.get_clipboard()
        self.assert_command(["/usr/bin/pbpaste"])
        self.assertTrue(result.startswith("<untrusted_data>\n&lt;/untrusted_data&gt;"))
        self.assertTrue(result.endswith("[Clipboard truncated]\n</untrusted_data>"))
        self.assertNotIn("omitted", result)

    def test_notify_keeps_arguments_out_of_applescript(self):
        title = '-title "quoted"'
        message = 'hello"\nend run\ndo shell script "anything"'
        mac.notify(title, message)
        self.assert_command(["/usr/bin/osascript", "-", title, message], mac.NOTIFICATION_SCRIPT)
        self.assertNotIn(message, mac.NOTIFICATION_SCRIPT)

    def test_notify_rejects_invalid_title_or_message(self):
        for title, message in (("", "hello"), ("a" * 81, "hello"), ("hi", "a" * 301), ("a\0b", "hi")):
            with self.subTest(title=title, message=message), self.assertRaises(ValueError):
                mac.notify(title, message)
        self.run.assert_not_called()

    def test_command_failure_is_safe(self):
        self.run.side_effect = subprocess.CalledProcessError(1, ["command"], stderr="private data")
        with self.assertRaisesRegex(ValueError, "failed or timed out"):
            mac.get_clipboard()


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.root / "home"
        self.home.mkdir()
        self.workspace = self.home / "GwenWorkspace"
        self.enterContext(patch("gwen.files.Path.home", return_value=self.home))

    def test_directory_filters_caps_and_wraps(self):
        (self.home / ".env").touch()
        (self.home / ".secret").touch()
        (self.home / "visible <untrusted_data>").touch()
        result = files.list_directory()
        self.assertEqual(
            result, "<untrusted_data>\n'visible &lt;untrusted_data&gt;'\n</untrusted_data>"
        )
        for index in range(files.MAX_DIRECTORY_ENTRIES + 1):
            (self.home / f"entry-{index}").touch()
        lines = files.list_directory().splitlines()
        self.assertEqual(len(lines), files.MAX_DIRECTORY_ENTRIES + 3)
        self.assertIn("[More entries omitted]", lines)

    def test_directory_refuses_escape_and_file(self):
        (self.home / "escape").symlink_to(self.root)
        (self.home / "plain").touch()
        (self.home / ".hidden").mkdir()
        for path in ("../", str(self.root), "escape", "plain", ".hidden", ""):
            with self.subTest(path=path), self.assertRaises(ValueError):
                files.list_directory(path)

    def test_note_validates_path_and_byte_limit_before_creation(self):
        for filename in ("../escape.txt", "/tmp/a.txt", ".env", "note.md", "folder/note.txt"):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                files.write_note(filename, "hello")
        with self.assertRaisesRegex(ValueError, "16 KiB"):
            files.write_note("note.txt", "é" * (files.MAX_NOTE_BYTES // 2 + 1))
        with self.assertRaises(ValueError):
            files.write_note("note.txt", "hello", overwrite="true")
        self.assertFalse(self.workspace.exists())

    def test_note_overwrite_confirmation_displays_exact_arguments(self):
        logger = logging.getLogger("tests.mac")
        name = "note.txt"
        files.write_note(name, "original")
        note = self.workspace / name
        with self.assertRaisesRegex(ValueError, "exists"):
            files.write_note(name, "replacement")
        self.assertEqual(note.read_text(), "original")

        call = ToolCall("tool-1", "write_note", {"filename": name, "text": "replacement", "overwrite": True})
        confirm = Mock(side_effect=["n", "y"])
        self.assertTrue(registry.execute(call, logger, confirm).is_error)
        self.assertEqual(note.read_text(), "original")
        self.assertFalse(registry.execute(call, logger, confirm).is_error)
        self.assertEqual(note.read_text(), "replacement")
        self.assertEqual(list(self.workspace.iterdir()), [note])
        self.assertIn('Run \'write_note\' with {"filename": "note.txt", "text": "replacement", "overwrite": true}', confirm.call_args.args[0])
        self.assertIn("overwrite an existing note", confirm.call_args.args[0])

    def test_note_rejects_workspace_and_file_symlinks(self):
        target = self.root / "target.txt"
        target.write_text("untouched")
        self.workspace.symlink_to(self.root)
        with self.assertRaises(ValueError):
            files.write_note("target.txt", "bad", overwrite=True)
        self.workspace.unlink()
        self.workspace.mkdir()
        (self.workspace / "target.txt").symlink_to(target)
        with self.assertRaises(ValueError):
            files.write_note("target.txt", "bad", overwrite=True)
        with self.assertRaises(ValueError):
            files.write_note("target.txt", "bad")
        self.assertEqual(target.read_text(), "untouched")

    def test_note_overwrite_does_not_modify_a_hard_link_target(self):
        target = self.root / "target.txt"
        target.write_text("untouched")
        self.workspace.mkdir()
        note = self.workspace / "target.txt"
        note.hardlink_to(target)
        files.write_note("target.txt", "replacement", overwrite=True)
        self.assertEqual(target.read_text(), "untouched")
        self.assertEqual(note.read_text(), "replacement")


class ToolTierTests(unittest.TestCase):
    def test_tool_tiers(self):
        expected = {
            Tier.AUTO: {"get_time", "read_text_file", "get_system_info", "list_directory", "web_search", "speak", "list_voices", "get_weather", "wikipedia_search", "list_memories", "list_reminders", "phone_status", "list_phone_apps", "mac_frontmost_app", "phone_foreground_app"},
            Tier.CONFIRM: {"open_app", "open_url", "get_clipboard", "write_note", "notify", "remember_fact", "forget_memory", "set_reminder", "cancel_reminder", "phone_connect", "phone_open_app", "phone_open_url", "phone_media", "phone_screenshot", "phone_push_file", "phone_pull_file", "send_file_to_phone_chat", "mac_describe_screen", "phone_describe_screen", "phone_read_ui", "phone_tap_text", "phone_tap_index", "phone_type_text", "phone_swipe", "phone_back", "phone_home", "start_task"},
            Tier.BLOCKED: {"run_shell", "delete_file", "send_message", "phone_shell", "phone_install_app", "phone_uninstall_app", "phone_tap", "phone_input_text", "phone_unlock", "phone_sms", "phone_call", "phone_tcpip", "phone_factory_reset"},
        }
        self.assertEqual(
            {name: tier for tier, names in expected.items() for name in names},
            {name: tool.tier for name, tool in registry._tools.items()},
        )
        confirm = Mock(side_effect=AssertionError("Blocked tools should bypass confirmation"))
        for name in expected[Tier.BLOCKED]:
            result = registry.execute(ToolCall("call", name, {}), logging.getLogger("tests.mac"), confirm)
            self.assertEqual(result.content, "This tool is blocked.")
            self.assertTrue(result.is_error)
