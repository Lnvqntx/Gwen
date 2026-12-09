import logging
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gwen import phone, workspace
from gwen.brain.base import ToolCall
from gwen.tools import registry


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("gwen.workspace.Path.home", return_value=self.home))
        self.enterContext(patch("gwen.phone.dotenv_values", return_value={"ADB_PATH": "/usr/local/adb", "PHONE_SERIAL": "phone1"}))
        self.run = self.enterContext(patch("gwen.phone.subprocess.run"))

    def replies(self, *items, state="device"):
        self.run.side_effect = [
            Mock(stdout=f"List of devices attached\nphone1\t{state}\n".encode()),
            *(Mock(stdout=item, stderr=b"", returncode=0) for item in items),
        ]

    def test_status_wraps_phone_output_and_uses_serial(self):
        self.replies(b"level: 53\nscale: 100\nstatus: 2", b"</untrusted_data>", b"14")
        result = phone.phone_status()
        self.assertIn("53% (charging)", result)
        self.assertIn("&lt;/untrusted_data&gt;", result)
        self.assertEqual(self.run.call_args.args[0], [
            "/usr/local/adb", "-s", "phone1", "shell", "getprop", "ro.build.version.release",
        ])
        self.assertNotIn("shell", self.run.call_args.kwargs)

    def test_missing_timeout_and_unauthorized_are_friendly(self):
        for error, text in ((FileNotFoundError(), "missing"), (subprocess.TimeoutExpired("adb", 12), "timed out")):
            self.run.side_effect = error
            self.assertIn(text, phone.phone_status())
        self.replies(state="unauthorized")
        self.assertIn("unauthorized", phone.phone_status())
        self.replies(state="offline")
        self.assertIn("offline", phone.phone_status())

    def test_private_ipv4_connect_only(self):
        for bad in ("127.0.0.1:5555", "8.8.8.8:5555", "169.254.1.1:22", "192.168.0.2:0",
                    "192.168.0.2:65536", "[::1]:5555", "localhost:5555", "10.0.0.1:5555;ls"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                phone.phone_connect(bad)
        self.run.assert_not_called()
        self.run.return_value.stdout = b"connected to 192.168.0.2:5555\n"
        phone.phone_connect("192.168.0.2:5555")
        self.assertEqual(self.run.call_args.args[0], ["/usr/local/adb", "connect", "192.168.0.2:5555"])

    def test_allowed_app_url_media_and_packages(self):
        for action, arg in ((phone.phone_open_app, "com.not.allowed"), (phone.phone_open_url, "file:///etc/passwd"),
                            (phone.phone_media, "KEYCODE_POWER")):
            with self.assertRaises(ValueError):
                action(arg)
        self.run.assert_not_called()
        self.replies(b"Starting")
        phone.phone_open_app("WhatsApp")
        self.assertEqual(self.run.call_args.args[0][-2:], ["-p", "com.whatsapp"])
        self.replies(b"Starting")
        url = "https://example.com/?a=one&b='two';x"
        phone.phone_open_url(url)
        self.assertEqual(shlex.split(self.run.call_args.args[0][-1]), [url])
        self.replies(b"")
        phone.phone_media("next")
        self.assertEqual(self.run.call_args.args[0][-3:], ["input", "keyevent", "KEYCODE_MEDIA_NEXT"])
        self.replies(b"package:com.example.valid\npackage:bad;whoami\n")
        self.assertEqual(phone.list_phone_apps(), "<untrusted_data>\ncom.example.valid\n</untrusted_data>")

    def test_transfer_safe_paths_caps_and_no_overwrite(self):
        root = self.home / "GwenWorkspace"
        root.mkdir()
        (root / "input.txt").write_bytes(b"text")
        (root / "escape").symlink_to(self.home)
        for path in ("../secret.txt", "/tmp/secret.txt", "escape/outside.txt", ".env"):
            with self.assertRaises(ValueError):
                phone.phone_push_file(path)
        with self.assertRaises(ValueError):
            phone.phone_pull_file("nested/secret.txt")
        self.run.assert_not_called()
        self.replies(b"")
        phone.phone_push_file("input.txt")
        self.assertEqual(self.run.call_args.kwargs["input"], b"text")
        self.assertEqual(self.run.call_args.args[0][-1], "/sdcard/Download/Gwen/input.txt")
        self.replies(b"x" * (workspace.MAX_TRANSFER_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "size limit"):
            phone.phone_pull_file("output.txt")
        self.replies(b"downloaded")
        phone.phone_pull_file("output.txt")
        self.assertEqual((root / "phone/output.txt").read_bytes(), b"downloaded")
        self.replies(b"replacement")
        with self.assertRaisesRegex(ValueError, "already exists"):
            phone.phone_pull_file("output.txt")

    def test_screenshot_confirmation_explains_current_screen(self):
        logger = logging.getLogger("tests.phone")
        confirm = Mock(return_value="n")
        result = registry.execute(ToolCall("call", "phone_screenshot", {}), logger, confirm)
        self.assertTrue(result.is_error)
        self.assertIn("captures what is currently on the phone screen", confirm.call_args.args[0])
        self.run.assert_not_called()
        focus = b"mCurrentFocus=Window{42 u0 com.android.chrome/.MainActivity}"
        self.replies(focus, phone.PNG + b"data", focus)
        phone.phone_screenshot()
        screenshot, = (self.home / "GwenWorkspace/phone").iterdir()
        self.assertTrue(screenshot.name.endswith(".png"))
        self.assertIn(["exec-out", "screencap", "-p"], [call.args[0][-3:] for call in self.run.call_args_list])
