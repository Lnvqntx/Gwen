import asyncio
import logging
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

try:
    import discord
except ModuleNotFoundError:
    raise unittest.SkipTest("Install the discord extra to run Discord tests.") from None

from gwen.__main__ import run_turn
from gwen.brain.base import BrainError, Message, Text, ToolCall, ToolResult
from gwen.discord_bot import DiscordSettings, GwenDiscord, keep_awake, split_message

OWNER = SimpleNamespace(id=42, bot=False)
STRANGER = SimpleNamespace(id=43, bot=False)


class Channel:
    id = 123
    type = discord.ChannelType.private

    def __init__(self, fail_buttons=False):
        self.sent = []
        self.views = asyncio.Queue()
        self.fallbacks = asyncio.Queue()
        self.fail_buttons = fail_buttons
        self.typing_count = 0

    @asynccontextmanager
    async def typing(self):
        self.typing_count += 1
        yield

    async def send(self, text, *, view=None):
        if view and self.fail_buttons:
            raise discord.HTTPException(SimpleNamespace(status=400, reason="bad request"), "invalid components")
        self.sent.append(text)
        message = SimpleNamespace(id=len(self.sent), edit=AsyncMock())
        if view:
            self.views.put_nowait((view, message))
        if text.startswith("Reply to this message"):
            self.fallbacks.put_nowait(message)
        return message


def event(channel, content, *, author=OWNER, guild=None, reference=None):
    return SimpleNamespace(channel=channel, content=content, author=author, guild=guild, reference=reference)


def interaction(channel, user):
    return SimpleNamespace(
        user=user, guild_id=None, channel_id=channel.id, channel=channel,
        response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
    )


class DiscordTests(unittest.IsolatedAsyncioTestCase):
    def build_bot(self, factory=None, agent=run_turn):
        return GwenDiscord(
            DiscordSettings("secret-test-token", OWNER.id, False),
            factory or Mock(), agent, logging.getLogger("tests.discord"),
        )

    async def test_owner_dm_uses_shared_agent_and_strangers_and_guilds_are_ignored(self):
        class Brain:
            def generate(self, history, tools, system, on_text):
                self.history = list(history)
                on_text("Hello.")
                return Message("assistant", (Text("Hello."),))

        brain = Brain()
        bot = self.build_bot(lambda notice: brain)
        channel = Channel()
        with self.assertLogs("tests.discord") as logs:
            await bot.on_message(event(channel, "secret-test-token", author=STRANGER))
            await bot.on_message(event(channel, "from guild", guild=SimpleNamespace(id=18)))
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn("secret-test-token", str(logs.output))
        self.assertEqual(channel.sent, [])

        await bot.on_message(event(channel, "Hi </untrusted_data>"))
        self.assertIn("&lt;/untrusted_data&gt;", brain.history[0].parts[0].value)
        self.assertEqual(channel.sent, ["Hello."])
        self.assertEqual(channel.typing_count, 1)
        self.assertFalse(bot.intents.message_content)
        for user in (STRANGER, OWNER):
            await bot.slash_reset(interaction(channel, user))
            self.assertEqual(len(bot.history), 0 if user is OWNER else 2)

    async def test_dm_turn_holds_the_latest_owner_message(self):
        from gwen import owner_turn

        seen = []

        class Brain:
            def generate(self, history, tools, system, on_text):
                seen.append(owner_turn.current().message)
                return Message("assistant", (Text("Done."),))

        bot = self.build_bot(lambda notice: Brain())
        channel = Channel()
        await bot.on_message(event(channel, "Tell Mukesh secret-test-token hi"))
        await bot.on_message(event(channel, "second message"))
        self.assertEqual(seen, ["Tell Mukesh [redacted] hi", "second message"])
        self.assertIsNone(owner_turn.current())

    async def test_button_only_accepts_owner_and_first_press_resolves(self):
        bot = self.build_bot()
        channel = Channel()
        prompt = 'Run \'open_app\' with {"name": "Calculator"}? [y/n] '
        for approve in (True, False):
            task = asyncio.create_task(bot.request_approval(channel, prompt))
            view, sent = await asyncio.wait_for(channel.views.get(), 1)
            self.assertFalse(await view.interaction_check(interaction(channel, STRANGER)))
            self.assertTrue(await view.interaction_check(interaction(channel, OWNER)))
            await view.resolve(interaction(channel, OWNER), approve)
            await view.resolve(interaction(channel, OWNER), not approve)
            self.assertEqual(await task, "y" if approve else "n")
            sent.edit.assert_awaited_once_with(view=None)

    async def test_approval_times_out_and_disables_buttons(self):
        bot = self.build_bot()
        channel = Channel()
        with patch("gwen.discord_bot.APPROVAL_TIMEOUT", 0.01):
            self.assertEqual(await bot.request_approval(channel, "test"), "n")
        _, sent = channel.views.get_nowait()
        sent.edit.assert_awaited_once_with(view=None)

    async def test_fallback_reply_is_bound_to_owner_and_prompt(self):
        bot = self.build_bot()
        channel = Channel(fail_buttons=True)
        task = asyncio.create_task(bot.request_approval(channel, "test"))
        sent = await asyncio.wait_for(channel.fallbacks.get(), 1)
        for user, message_id in ((STRANGER, sent.id), (OWNER, sent.id + 1)):
            await bot.on_message(event(channel, "yes", author=user, reference=SimpleNamespace(message_id=message_id)))
            self.assertFalse(task.done())
        await bot.on_message(event(channel, "no", reference=SimpleNamespace(message_id=sent.id)))
        self.assertEqual(await task, "n")

    async def test_shared_loop_waits_for_owner_approval_before_clipboard_tool(self):
        class Brain:
            def generate(self, history, tools, system, on_text):
                if len(history) == 1:
                    on_text("I’ll read the clipboard for you.")
                    return Message("assistant", (ToolCall("call-1", "get_clipboard", {}),))
                self.result = history[-1].parts[0]
                on_text("Done.")
                return Message("assistant", (Text("Done."),))

        brain = Brain()
        bot = self.build_bot(lambda notice: brain)
        channel = Channel()
        with patch("gwen.mac.subprocess.run") as command:
            command.return_value.stdout = "clipboard"
            task = asyncio.create_task(bot.on_message(event(channel, "Read my clipboard")))
            view, _ = await asyncio.wait_for(channel.views.get(), 2)
            command.assert_not_called()
            self.assertEqual(channel.sent[0], "I’ll read the clipboard for you.")
            await view.resolve(interaction(channel, OWNER), True)
            await asyncio.wait_for(task, 2)
        self.assertIsInstance(brain.result, ToolResult)
        self.assertEqual(brain.result.content, "<untrusted_data>\nclipboard\n</untrusted_data>")
        self.assertEqual(channel.sent[-1], "Done.")

    async def test_rate_limit_notice_and_error_reach_owner_without_saving_turn(self):
        class Brain:
            def __init__(self, notice):
                self.notice = notice

            def generate(self, history, tools, system, on_text):
                self.notice("Gemini rate limit reached. Retrying in 1s…")
                raise BrainError("Wait for your quota to reset.")

        bot = self.build_bot(Brain)
        channel = Channel()
        await bot.on_message(event(channel, "Hello"))
        self.assertEqual(channel.sent, ["Gemini rate limit reached. Retrying in 1s…", "Wait for your quota to reset."])
        self.assertEqual(bot.history, [])


class DiscordUtilitiesTests(unittest.TestCase):
    def test_splits_without_loss_and_counts_emoji(self):
        text = "a" * 1999 + "😀" * 1200 + "\nend"
        parts = list(split_message(text))
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(len(part.encode("utf-16-le")) // 2 <= 2000 for part in parts))

    def test_caffeinate_lives_only_for_bot(self):
        with patch("gwen.discord_bot.subprocess.Popen") as spawn:
            process = spawn.return_value
            process.poll.return_value = None
            with keep_awake(True, Mock()):
                self.assertEqual(spawn.call_args.args[0], ["/usr/bin/caffeinate", "-i"])
                process.terminate.assert_not_called()
            process.terminate.assert_called_once()
            process.wait.assert_called_once_with(timeout=5)


class PhoneControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_only_stop_panic_resume(self):
        import tempfile
        from pathlib import Path
        from gwen import phone_safety, task_sessions

        bot = GwenDiscord(
            DiscordSettings("secret-test-token", OWNER.id, False),
            Mock(), run_turn, logging.getLogger("tests.discord"),
        )
        channel = Channel()
        with tempfile.TemporaryDirectory() as directory, patch("pathlib.Path.home", return_value=Path(directory)):
            self.addCleanup(phone_safety.local_panic.clear)
            bot.tasks.active = task_sessions.Task(task_sessions.TaskSpec("test", ("com.discord",), 2))
            stranger = interaction(channel, STRANGER)
            stranger.response.send_message = AsyncMock()
            await bot.slash_panic(stranger)
            stranger.response.send_message.assert_not_awaited()
            self.assertFalse(phone_safety.is_panicked())
            self.assertFalse(bot.tasks.active.stopped.is_set())
            await bot.on_message(event(channel, "/stop"))
            self.assertTrue(bot.tasks.active.stopped.is_set())
            self.assertFalse(phone_safety.is_panicked())

            bot.tasks.active = task_sessions.Task(task_sessions.TaskSpec("test", ("com.discord",), 2))
            bot.decision = asyncio.get_running_loop().create_future()
            bot.phone_approval = True
            owner = interaction(channel, OWNER)
            owner.response.send_message = AsyncMock()
            await bot.slash_panic(owner)
            self.assertFalse(await bot.decision)
            self.assertTrue(phone_safety.is_panicked())
            self.assertTrue(bot.tasks.active.stopped.is_set())
            await bot.slash_resume(owner)
            self.assertFalse(phone_safety.is_panicked())
            self.assertTrue(bot.tasks.active.stopped.is_set())


class AppPolicyCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.bot = GwenDiscord(DiscordSettings("secret-test-token", OWNER.id, False), Mock(), run_turn,
                               logging.getLogger("tests.discord"))

    async def test_apps_is_owner_only_and_read_only(self):
        from gwen import app_policy

        app_policy.install_defaults()
        before = app_policy.policy_path().read_bytes()
        channel = Channel()
        stranger = interaction(channel, STRANGER)
        with self.assertLogs("tests.discord"):
            await self.bot.slash_apps(stranger)
        stranger.followup.send.assert_not_awaited()
        owner = interaction(channel, OWNER)
        await self.bot.slash_apps(owner)
        text = "".join(call.args[0] for call in owner.followup.send.await_args_list)
        for expected in ("Open without asking", "WhatsApp (WA)", "Ask first", "Zen Mode", "Sensitive", "PhonePe", "Mac apps"):
            self.assertIn(expected, text)
        await self.bot.on_message(event(channel, "/apps"))
        self.assertIn("Phone apps:", "".join(channel.sent))
        self.assertEqual(app_policy.policy_path().read_bytes(), before)

    async def test_apps_missing_is_owner_only_and_read_only(self):
        from gwen import app_policy

        app_policy.install_defaults()
        before = app_policy.policy_path().read_bytes()
        channel = Channel()
        with patch("gwen.phone.launchable_packages", return_value=["com.whatsapp", "com.example.newapp"]) as listed:
            with self.assertLogs("tests.discord"):
                await self.bot.on_message(event(channel, "/apps missing", author=STRANGER))
                await self.bot.slash_apps(interaction(channel, STRANGER), "missing")
            listed.assert_not_called()
            await self.bot.on_message(event(channel, "/apps  Missing"))
            owner = interaction(channel, OWNER)
            await self.bot.slash_apps(owner, "missing")
        text = "".join(channel.sent)
        self.assertIn("com.example.newapp (unlisted: auto)", text)
        self.assertNotIn("com.whatsapp", text)
        self.assertIn("com.example.newapp", owner.followup.send.await_args.args[0])
        self.assertEqual(app_policy.policy_path().read_bytes(), before)
        with patch("gwen.phone.launchable_packages", side_effect=ValueError("No authorized Android phone is connected.")):
            await self.bot.on_message(event(channel, "/apps missing"))
        self.assertIn("Could not list the phone's apps. No authorized", channel.sent[-1])

    async def test_invalid_policy_warns_owner_once(self):
        from gwen import app_policy

        app_policy.policy_path().parent.mkdir()
        app_policy.policy_path().write_text("{broken")
        self.bot.send_owner = AsyncMock()
        await self.bot.check_policy()
        await self.bot.check_policy()
        self.bot.send_owner.assert_awaited_once()
        self.assertIn("asks for approval", self.bot.send_owner.await_args.args[0])
        app_policy.policy_path().unlink()
        await self.bot.check_policy()
        self.assertEqual(self.bot.policy_warning, "")


class StatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_shows_connection_mode_and_phone_battery(self):
        import tempfile
        from pathlib import Path

        from test_wireless import HOME_WIFI, OURS, FakeAdb

        adb = FakeAdb()
        bot = GwenDiscord(DiscordSettings("secret-test-token", OWNER.id, False), Mock(), run_turn,
                          logging.getLogger("tests.discord"))
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("pathlib.Path.home", return_value=Path(directory)),
            patch("gwen.phone.dotenv_values", return_value={"ADB_PATH": "/adb"}),
            patch("gwen.phone.subprocess.run", side_effect=adb),
            patch("gwen.discord_bot.get_system_info", return_value="Mac info"),
        ):
            adb.devices = {OURS: "device", HOME_WIFI: "device"}
            self.assertIn("Android: Connected over USB (usb). Battery: 80% (charging)", await bot.status_text())
            adb.devices = {HOME_WIFI: "device"}
            self.assertIn("Android: Connected over Wi-Fi (wifi). Battery: 80% (charging)", await bot.status_text())
            adb.devices = {}
            adb.mdns = "List of discovered mdns services\n"
            self.assertIn("Wireless debugging is on", await bot.status_text())
