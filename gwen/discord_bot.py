import asyncio
import re
import subprocess
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field

import aiohttp
import discord
from discord import app_commands
from dotenv import dotenv_values

from .brain.base import BrainError, Message, Text
from .mac import battery_info, get_system_info
from .service import BatteryAlert
from .tool_data import untrusted_data

APPROVAL_TIMEOUT = 120
MESSAGE_LIMIT = 2000


@dataclass(frozen=True)
class DiscordSettings:
    token: str = field(repr=False)
    owner_id: int
    keep_awake: bool
    low_battery_percent: int = 15

    @classmethod
    def load(cls):
        values = dotenv_values(".env", interpolate=False)
        token = (values.get("DISCORD_BOT_TOKEN") or "").strip()
        owner = (values.get("DISCORD_OWNER_ID") or "").strip()
        keep_awake = (values.get("KEEP_AWAKE") or "false").strip().lower()
        if not token:
            raise ValueError("Set DISCORD_BOT_TOKEN in .env.")
        if not owner.isascii() or not owner.isdigit() or len(owner) > 20 or not 0 < int(owner) < 2**64:
            raise ValueError("Set DISCORD_OWNER_ID to your numeric Discord user ID.")
        if keep_awake not in {"true", "false"}:
            raise ValueError("Set KEEP_AWAKE to true or false.")
        threshold = (values.get("LOW_BATTERY_PERCENT") or "15").strip()
        if not threshold.isascii() or not threshold.isdigit() or len(threshold) > 2 or not 1 <= int(threshold) <= 99:
            raise ValueError("Set LOW_BATTERY_PERCENT to a number between 1 and 99.")
        return cls(token, int(owner), keep_awake == "true", int(threshold))


def split_message(text, limit=MESSAGE_LIMIT):
    # Count UTF-16 code units conservatively, including emoji outside the BMP.
    chunk = []
    units = 0
    for character in text:
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > limit:
            yield "".join(chunk)
            chunk.clear()
            units = 0
        chunk.append(character)
        units += width
    if chunk:
        yield "".join(chunk)


class ApprovalView(discord.ui.View):
    def __init__(self, owner_id, channel_id, decision, logger):
        super().__init__(timeout=APPROVAL_TIMEOUT)
        self.owner_id = owner_id
        self.channel_id = channel_id
        self.decision = decision
        self.logger = logger

    async def interaction_check(self, interaction):
        allowed = (
            interaction.user.id == self.owner_id and interaction.guild_id is None
            and interaction.channel_id == self.channel_id and not interaction.user.bot
        )
        if not allowed:
            self.logger.info("ignored unauthorized Discord button interaction")
            with suppress(discord.HTTPException):
                await interaction.response.defer()
        return allowed

    async def resolve(self, interaction, approved):
        if not self.decision.done():
            self.decision.set_result(approved)
        self.stop()
        with suppress(discord.HTTPException):
            await interaction.response.defer()

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
    async def approve(self, interaction, button):
        await self.resolve(interaction, True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
    async def deny(self, interaction, button):
        await self.resolve(interaction, False)

    async def on_timeout(self):
        if not self.decision.done():
            self.decision.set_result(False)


@dataclass
class TextApproval:
    channel_id: int
    message_id: int
    decision: asyncio.Future


class GwenDiscord(discord.Client):
    def __init__(self, settings, brain_factory, agent_turn, logger, config=None):
        intents = discord.Intents.none()
        intents.dm_messages = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.settings = settings
        self.brain_factory = brain_factory
        self.agent_turn = agent_turn
        self.log = logger
        self.config = config
        self.started = time.monotonic()
        self.last_error = "None"
        self.battery_alert = BatteryAlert(settings.low_battery_percent)
        self.monitor = None
        self.history = []
        self.turn_lock = asyncio.Lock()
        self.decision = None
        self.resetting = False
        self.text_approval = None
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(app_commands.Command(
            name="reset", description="Clear Gwen’s conversation memory.",
            callback=self.slash_reset,
            allowed_contexts=app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=False),
        ))

        self.tree.add_command(app_commands.Command(
            name="status", description="Show Gwen’s status.",
            callback=self.slash_status,
            allowed_contexts=app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=False),
        ))

    async def setup_hook(self):
        try:
            await self.tree.sync()
        except (discord.HTTPException, aiohttp.ClientError, OSError):
            self.record_error("Discord slash command sync unavailable")
        self.monitor = asyncio.create_task(self.monitor_service())

    def record_error(self, summary):
        self.last_error = summary
        self.log.info("%s", summary)

    async def on_error(self, event_method, *args, **kwargs):
        self.record_error("Discord event failed")

    async def on_disconnect(self):
        if not self.is_closed():
            self.record_error("Discord gateway disconnected; reconnecting")

    async def on_ready(self):
        self.log.info("Discord gateway ready")

    async def monitor_service(self):
        while True:
            await self.wait_until_ready()
            try:
                await self.background_tick()
            except (discord.HTTPException, aiohttp.ClientError, OSError, ValueError):
                self.record_error("Background check could not complete")
            await asyncio.sleep(30)

    async def send_owner(self, text):
        if not self.is_ready():
            raise OSError("Discord is reconnecting")
        owner = self.get_user(self.settings.owner_id) or await self.fetch_user(self.settings.owner_id)
        await self.send_text(owner, text)

    async def background_tick(self):
        percent, state = await asyncio.to_thread(battery_info)
        now = time.monotonic()
        if self.battery_alert.due(percent, state, now):
            await self.send_owner(f"Low battery: {percent}% and discharging.")
            self.battery_alert.sent(now)

    async def status_text(self):
        try:
            system = await asyncio.to_thread(get_system_info)
        except (ValueError, OSError):
            system = "Battery and disk information unavailable."
            self.record_error("Mac system information unavailable")
        brain = self.config.provider if self.config else "unknown"
        model = (self.config.model or "none") if self.config else "unknown"
        if self.settings.token in model or not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", model):
            model = "unavailable"
        uptime = int(time.monotonic() - self.started)
        return (
            f"Uptime: {uptime // 3600}h {uptime % 3600 // 60}m {uptime % 60}s\n"
            f"{system}\nBrain: {brain} / {model}\n"
            f"Pending reminders: 0\nLast error: {self.last_error}"
        )

    async def slash_status(self, interaction: discord.Interaction):
        if not self.authorized(interaction.user, interaction.channel, interaction.guild_id):
            self.log.info("ignored unauthorized Discord command")
            with suppress(discord.HTTPException):
                await interaction.response.defer()
            return
        await interaction.response.defer(thinking=True)
        await interaction.followup.send(await self.status_text())

    def authorized(self, user, channel, guild_id):
        return (
            user.id == self.settings.owner_id and not user.bot and guild_id is None
            and channel is not None and channel.type == discord.ChannelType.private
        )

    async def slash_reset(self, interaction: discord.Interaction):
        if not self.authorized(interaction.user, interaction.channel, interaction.guild_id):
            self.log.info("ignored unauthorized Discord command")
            with suppress(discord.HTTPException):
                await interaction.response.defer()
            return
        await interaction.response.defer(thinking=True)
        await self.reset()
        await interaction.followup.send("Conversation reset.")

    async def reset(self):
        self.resetting = True
        try:
            if self.decision is not None and not self.decision.done():
                self.decision.set_result(False)
            async with self.turn_lock:
                self.history.clear()
        finally:
            self.resetting = False

    async def send_text(self, channel, text):
        text = text.replace(self.settings.token, "[redacted]")
        for chunk in split_message(text):
            await channel.send(chunk)

    async def request_approval(self, channel, prompt):
        if self.settings.token in prompt or self.is_closed() or self.resetting:
            return "n"
        decision = asyncio.get_running_loop().create_future()
        self.decision = decision
        view = ApprovalView(self.settings.owner_id, channel.id, decision, self.log)
        button_message = None
        try:
            # Encode literal backticks as JSON escapes before fencing the preview.
            preview = prompt.removesuffix(" [y/n] ").replace(chr(96), r"\u0060")
            fence = chr(96) * 3
            for chunk in split_message(preview, limit=MESSAGE_LIMIT - 8):
                await channel.send(f"{fence}\n{chunk}\n{fence}")
            try:
                button_message = await channel.send("Approve this Mac action?", view=view)
            except discord.HTTPException:
                view.stop()
                message = await channel.send(
                    "Reply to this message with yes or no within two minutes."
                )
                self.text_approval = TextApproval(channel.id, message.id, decision)
            try:
                approved = await asyncio.wait_for(decision, timeout=APPROVAL_TIMEOUT)
            except TimeoutError:
                approved = False
            return "y" if approved else "n"
        except discord.HTTPException:
            self.log.info("Discord approval could not be delivered")
            return "n"
        finally:
            self.text_approval = None
            self.decision = None
            view.stop()
            if button_message is not None:
                with suppress(discord.HTTPException):
                    await button_message.edit(view=None)

    async def on_message(self, message):
        if not self.authorized(message.author, message.channel, message.guild.id if message.guild else None):
            self.log.info("ignored unauthorized Discord message")
            return
        text = message.content.strip()
        if not text:
            return
        channel = message.channel
        if text.casefold() in {"yes", "no"} and (self.decision is not None or message.reference):
            self.resolve_text_approval(message, text.casefold() == "yes")
            return
        if text.casefold() == "/status":
            await self.send_text(channel, await self.status_text())
            return
        if text.casefold() == "/reset":
            await self.reset()
            await self.send_text(channel, "Conversation reset.")
            return
        if self.turn_lock.locked():
            await self.send_text(channel, "Gwen is still working on your previous message.")
            return

        async with self.turn_lock, channel.typing():
            history = [*self.history, Message("user", (Text(
                "Authenticated Discord owner request:\n" + untrusted_data(
                    text.replace(self.settings.token, "[redacted]")
                )
            ),))]
            loop = asyncio.get_running_loop()
            try:
                await asyncio.to_thread(self.run_dm_turn, loop, channel, history)
            except BrainError as exc:
                self.record_error("Brain request failed")
                await self.send_text(channel, str(exc))
            except discord.HTTPException:
                self.log.info("Discord reply could not be delivered")
            else:
                self.history = history

    def resolve_text_approval(self, message, approved):
        pending = self.text_approval
        reference = message.reference
        if (
            pending and message.channel.id == pending.channel_id and reference
            and reference.message_id == pending.message_id and not pending.decision.done()
        ):
            pending.decision.set_result(approved)

    def run_dm_turn(self, loop, channel, history):
        parts = []

        def deliver(coroutine):
            future = asyncio.run_coroutine_threadsafe(coroutine, loop)
            try:
                return future.result(timeout=APPROVAL_TIMEOUT + 20)
            except TimeoutError:
                future.cancel()
                raise BrainError("Discord delivery timed out.") from None

        def flush():
            text = "".join(parts).strip()
            parts.clear()
            if text:
                deliver(self.send_text(channel, text))

        def confirm(prompt):
            flush()
            return deliver(self.request_approval(channel, prompt))

        def notice(text):
            deliver(self.send_text(channel, text))

        brain = self.brain_factory(notice)
        self.agent_turn(brain, history, self.log, on_text=parts.append, confirm=confirm)
        flush()

    async def close(self):
        if self.monitor is not None:
            self.monitor.cancel()
            with suppress(asyncio.CancelledError):
                await self.monitor
            self.monitor = None
        if self.decision is not None and not self.decision.done():
            self.decision.set_result(False)
        await super().close()


@contextmanager
def keep_awake(enabled, logger):
    if not enabled:
        yield
        return
    try:
        process = subprocess.Popen(
            ["/usr/bin/caffeinate", "-i"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        logger.info("caffeinate could not start")
        yield
        return
    try:
        yield
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def run_discord(settings, config, http_client, logger, create_brain, agent_turn):
    def brain_factory(notice):
        return create_brain(config, http_client, notice=notice)

    async def start():
        delay = 2
        while True:
            bot = GwenDiscord(settings, brain_factory, agent_turn, logger, config)
            try:
                async with bot:
                    await bot.start(settings.token, reconnect=True)
                return
            except discord.HTTPException as exc:
                if exc.status < 500 and exc.status != 429:
                    raise
            except (aiohttp.ClientError, OSError, discord.GatewayNotFound, discord.ConnectionClosed) as exc:
                if isinstance(exc, discord.ConnectionClosed) and exc.code in {4004, 4010, 4011, 4012, 4013, 4014}:
                    raise
            logger.info("Discord connection unavailable; retrying in %ss", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)

    try:
        with keep_awake(settings.keep_awake, logger):
            print("Gwen is starting in Discord DM mode. Use Ctrl-C to stop.")
            asyncio.run(start())
    except (discord.DiscordException, OSError):
        logger.info("Discord startup failed")
        raise ValueError("Discord could not connect. Check the bot token and network connection.") from None
