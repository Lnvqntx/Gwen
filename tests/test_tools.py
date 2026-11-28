import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gwen.tools import MAX_FILE_BYTES, read_text_file, registry


class FileToolTests(unittest.TestCase):
    def test_demo_tools_only(self):
        self.assertEqual(
            [tool["name"] for tool in registry.definitions()],
            ["get_time", "read_text_file"],
        )

    def test_file_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "home"
            home.mkdir()
            outside = root / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            (home / "escape").symlink_to(outside)
            (home / "sample.txt").write_text("hello", encoding="utf-8")
            (home / "large.txt").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
            (home / "binary").write_bytes(b"hello\x00")
            (home / "invalid.txt").write_bytes(b"\xff")
            (home / ".ENV").write_text("secret", encoding="utf-8")
            os.mkfifo(home / "pipe")

            with patch("gwen.tools.Path.home", return_value=home):
                self.assertEqual(read_text_file("sample.txt"), "hello")
                for path in (
                    "../outside.txt",
                    str(outside),
                    "escape",
                    "large.txt",
                    "binary",
                    "invalid.txt",
                    ".ENV",
                    "pipe",
                    ".",
                ):
                    with self.subTest(path=path), self.assertRaises(ValueError):
                        read_text_file(path)
