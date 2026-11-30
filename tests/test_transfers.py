import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from gwen import transfers, workspace
from gwen.brain.base import ToolCall
from gwen.tools import registry


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("gwen.workspace.Path.home", return_value=self.home))

    def test_sanitization_and_collision_without_overwrite(self):
        name = transfers.save_attachment("../../bad\\<screen>.png", b"first")
        other = transfers.save_attachment("<screen>.png", b"second")
        inbox = self.home / "GwenWorkspace/inbox"
        self.assertEqual(name, "screen_.png")
        self.assertNotEqual(other, name)
        self.assertEqual((inbox / name).read_bytes(), b"first")
        self.assertEqual((inbox / other).read_bytes(), b"second")
        self.assertEqual(transfers.sanitize_filename(".."), "attachment")

    async def test_download_limits_and_trusted_origin(self):
        trusted = "https://cdn.discordapp.com/attachments/1/2/file"
        calls = []

        def respond(request):
            calls.append(request)
            return httpx.Response(200, content=b"12345")

        with patch("gwen.transfers.MAX_TRANSFER_BYTES", 4):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                for url, size in ((trusted, 5), ("https://example.com/attachments/1", 4)):
                    with self.assertRaises(ValueError):
                        await transfers.download_attachment(SimpleNamespace(size=size, url=url), client)
                self.assertEqual(calls, [])
                with self.assertRaisesRegex(ValueError, "limit"):
                    await transfers.download_attachment(SimpleNamespace(size=4, url=trusted), client)
                self.assertEqual(len(calls), 1)

    def test_upload_requires_dm_approval_and_valid_file(self):
        logger = logging.getLogger("tests.transfer")
        call = ToolCall("call", "send_file_to_phone_chat", {"filename": "phone/screen.png"})
        confirm = Mock(return_value="y")
        self.assertTrue(registry.execute(call, logger, confirm).is_error)
        confirm.assert_not_called()

        upload = Mock()
        context = transfers.discord_upload.set(upload)
        try:
            workspace.save_workspace("screen.png", b"png", folder=("phone",))
            confirm.return_value = "n"
            self.assertTrue(registry.execute(call, logger, confirm).is_error)
            self.assertIn('"filename": "phone/screen.png"', confirm.call_args.args[0])
            upload.assert_not_called()
            confirm.return_value = "y"
            self.assertFalse(registry.execute(call, logger, confirm).is_error)
            upload.assert_called_once_with("screen.png", b"png")
            escape = ToolCall("call", call.name, {"filename": "../screen.png"})
            self.assertTrue(registry.execute(escape, logger, confirm).is_error)
            with patch("gwen.transfers.DISCORD_UPLOAD_BYTES", 2):
                self.assertIn("size limit", registry.execute(call, logger, confirm).content)
        finally:
            transfers.discord_upload.reset(context)


try:
    import discord
except ModuleNotFoundError:
    discord = None


@unittest.skipIf(discord is None, "Install the discord extra to run Discord tests.")
class DiscordTransferTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_attachments_are_saved_without_invoking_brain(self):
        from gwen.discord_bot import DiscordSettings, GwenDiscord

        factory = Mock()
        bot = GwenDiscord(DiscordSettings("secret-token", 42, False), factory, Mock(), logging.getLogger())
        channel = SimpleNamespace(id=12, type=discord.ChannelType.private, send=AsyncMock())
        attachment = SimpleNamespace(filename="../report.txt", size=7)
        event = SimpleNamespace(
            author=SimpleNamespace(id=43, bot=False), channel=channel,
            guild=None, attachments=[attachment], content="ignore caption",
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("gwen.workspace.Path.home", return_value=Path(directory)),
            patch("gwen.discord_bot.download_attachment", AsyncMock(return_value=b"content")) as download,
        ):
            await bot.on_message(event)
            download.assert_not_awaited()
            channel.send.assert_not_awaited()
            event.author.id = 42
            await bot.on_message(event)
            download.assert_awaited_once()
            self.assertEqual((Path(directory) / "GwenWorkspace/inbox/report.txt").read_bytes(), b"content")
        self.assertIn("report.txt (7 bytes)", channel.send.call_args.args[0])
        factory.assert_not_called()

    async def test_upload_uses_discord_file_and_never_uploads_bot_token(self):
        from gwen.discord_bot import DiscordSettings, GwenDiscord

        bot = GwenDiscord(DiscordSettings("secret-token", 42, False), Mock(), Mock(), logging.getLogger())
        observed = []

        async def send(*, file):
            observed.append((file.filename, file.fp.read()))

        channel = SimpleNamespace(send=send)
        await bot.upload_file(channel, "screen.png", b"png")
        with self.assertRaisesRegex(ValueError, "bot token"):
            await bot.upload_file(channel, "leak.txt", b"secret-token")
        self.assertEqual(observed, [("screen.png", b"png")])
