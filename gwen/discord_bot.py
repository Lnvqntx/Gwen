import asyncio
import io
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, time as clock
from typing import Literal

import aiohttp
import discord
import httpx
from discord import app_commands
from dotenv import dotenv_values

from .brain.base import BrainError, Message, Text
from . import app_policy, hands, owner_turn, phone, phone_safety, storage
from .reminder_time import clock_time, local_zone
from .reminders import Scheduler
from .mac import battery_info, get_system_info
from .service import BatteryAlert
from .task_sessions import TaskManager, task_launcher
from .tools import registry
from .tool_data import untrusted_data
from .transfers import discord_upload, download_attachment, save_attachment

APPROVAL_TIMEOUT = 120
MESSAGE_LIMIT = 2000


@dataclass(frozen=True)
class DiscordSettings:
    token: str = field(repr=False)
    owner_id: int
    keep_awake: bool
    low_battery_percent: int = 15
    brief_time: clock | None = None
    home_city: str = ""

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
        brief = (values.get("MORNING_BRIEF_TIME") or "").strip()
        if brief and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", brief):
            raise ValueError("Set MORNING_BRIEF_TIME to HH:MM or leave it blank.")
        city = (values.get("HOME_CITY") or "").strip()
        if len(city) > 300:
            raise ValueError("HOME_CITY must be at most 300 characters.")
        return cls(token, int(owner), keep_awake == "true", int(threshold), clock_time(brief) if brief else None, city)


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
        self.tasks = TaskManager()
        self.started = time.monotonic()
        self.last_error = "None"
        self.battery_alert = BatteryAlert(settings.low_battery_percent)
        self.monitor = None
        self.battery_loaded = False
        self.scheduler = Scheduler(settings.brief_time, settings.home_city)
        self.history = []
        self.turn_lock = asyncio.Lock()
        self.decision = None
        self.phone_approval = False
        self.resetting = False
        self.text_approval = None
        self.policy_warning = ""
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

        for name, description, callback in (
            ("stop", "Stop the current phone task.", self.slash_stop),
            ("panic", "Stop the task and disable phone actions.", self.slash_panic),
            ("resume", "Re-enable phone actions.", self.slash_resume),
            ("apps", "List the app policy, or launchable phone apps missing from it (read-only).", self.slash_apps),
        ):
            self.tree.add_command(app_commands.Command(
                name=name, description=description, callback=callback,
                allowed_contexts=app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=False),
            ))

    def phone_control(self, action):
        try:
            if action == "resume":
                phone_safety.resume()
                return "Phone actions are enabled. Stopped tasks remain stopped."
            stopped = self.tasks.stop()
            if self.phone_approval and self.decision is not None and not self.decision.done():
                self.decision.set_result(False)
            if action == "panic":
                phone_safety.panic()
                return "Phone actions disabled. Use /resume to re-enable them."
            return "Phone task stopped." if stopped else "No active phone task."
        except OSError:
            self.record_error("Phone kill switch storage unavailable")
            return "Could not update the persistent kill switch. The current bot still denies actions after panic."

    async def slash_phone_control(self, interaction, action):
        if not self.authorized(interaction.user, interaction.channel, interaction.guild_id):
            self.log.info("ignored unauthorized Discord command")
            with suppress(discord.HTTPException):
                await interaction.response.defer()
            return
        await interaction.response.send_message(self.phone_control(action))

    async def slash_stop(self, interaction: discord.Interaction):
        await self.slash_phone_control(interaction, "stop")

    async def slash_panic(self, interaction: discord.Interaction):
        await self.slash_phone_control(interaction, "panic")

    async def slash_resume(self, interaction: discord.Interaction):
        await self.slash_phone_control(interaction, "resume")

    async def slash_apps(self, interaction: discord.Interaction, show: Literal["policy", "missing"] = "policy"):
        if not self.authorized(interaction.user, interaction.channel, interaction.guild_id):
            self.log.info("ignored unauthorized Discord command")
            with suppress(discord.HTTPException):
                await interaction.response.defer()
            return
        await interaction.response.defer(thinking=True)
        text = await (self.missing_apps_text() if show == "missing" else self.apps_text())
        for chunk in split_message(text):
            await interaction.followup.send(chunk)

    async def missing_apps_text(self):
        # Read-only: lists launchable phone apps; never writes the policy file.
        try:
            return await asyncio.to_thread(hands.missing_apps)
        except (OSError, ValueError) as exc:
            self.record_error("Phone app list unavailable")
            return f"Could not list the phone's apps. {exc}"

    async def apps_text(self):
        # Read-only: this never writes the policy file.
        try:
            return await asyncio.to_thread(app_policy.summary)
        except (OSError, ValueError):
            self.record_error("App policy unavailable")
            return "The app policy could not be read."

    async def check_policy(self):
        try:
            warning = (await asyncio.to_thread(app_policy.load)).warning
        except (OSError, ValueError):
            warning = "The bundled app policy could not be read. Every app open asks for approval."
        if warning and warning != self.policy_warning:
            self.record_error("App policy invalid")
            await self.send_owner(warning)
        self.policy_warning = warning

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
            except (discord.HTTPException, aiohttp.ClientError, OSError, ValueError, sqlite3.Error):
                self.record_error("Background check could not complete")
            await asyncio.sleep(30)

    async def send_owner(self, text):
        if not self.is_ready():
            raise OSError("Discord is reconnecting")
        owner = self.get_user(self.settings.owner_id) or await self.fetch_user(self.settings.owner_id)
        await self.send_text(owner, text)

    async def background_tick(self):
        now = datetime.now(UTC).astimezone(local_zone())
        await self.scheduler.tick(now, self.send_owner)
        await self.check_policy()
        try:
            percent, state = await asyncio.to_thread(battery_info)
        except (ValueError, OSError):
            self.record_error("Battery information unavailable")
            return
        if not self.battery_loaded:
            previous = await asyncio.to_thread(storage.get_state, "battery_alert")
            if previous:
                active, last_sent = previous.split(":", 1)
                self.battery_alert.alerted = active == "1"
                self.battery_alert.last_sent = float(last_sent)
            self.battery_loaded = True
        was_alerted = self.battery_alert.alerted
        timestamp = now.timestamp()
        if self.battery_alert.due(percent, state, timestamp):
            await self.send_owner(f"Low battery: {percent}% and discharging.")
            self.battery_alert.sent(timestamp)
        if was_alerted != self.battery_alert.alerted:
            value = f"{int(self.battery_alert.alerted)}:{self.battery_alert.last_sent}"
            await asyncio.to_thread(storage.set_state, "battery_alert", value)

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
        try:
            pending = await asyncio.to_thread(storage.pending_count)
        except (sqlite3.Error, OSError):
            pending = "unavailable"
            self.record_error("Reminder count unavailable")
        android = await asyncio.to_thread(phone.status)
        task = self.tasks.active
        task_status = ("stopping" if task.stopped.is_set() else "active") + f" ({task.id})" if task else "none"
        kill_status = "engaged" if phone_safety.is_panicked() else "off"
        uptime = int(time.monotonic() - self.started)
        return (
            f"Uptime: {uptime // 3600}h {uptime % 3600 // 60}m {uptime % 60}s\n"
            f"{system}\nAndroid: {android}\nBrain: {brain} / {model}\n"
            f"Pending reminders: {pending}\nPhone kill switch: {kill_status}\nPhone task: {task_status}\nLast error: {self.last_error}"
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
        phone_prompt = prompt.startswith(("Run 'phone_", "Run 'start_task'"))
        if phone_prompt and phone_safety.is_panicked():
            return "n"
        decision = asyncio.get_running_loop().create_future()
        self.decision = decision
        self.phone_approval = phone_prompt
        view = ApprovalView(self.settings.owner_id, channel.id, decision, self.log)
        button_message = None
        try:
            # Encode literal backticks as JSON escapes before fencing the preview.
            preview = prompt.removesuffix(" [y/n] ").replace(chr(96), r"\u0060")
            fence = chr(96) * 3
            for chunk in split_message(preview, limit=MESSAGE_LIMIT - 8):
                await channel.send(f"{fence}\n{chunk}\n{fence}")
            try:
                button_message = await channel.send("Approve this action?", view=view)
            except discord.HTTPException:
                view.stop()
                message = await channel.send(
                    "Reply to this message with yes or no within two minutes."
                )
                self.text_approval = TextApproval(channel.id, message.id, decision)
            try:
                task = self.tasks.active if phone_prompt else None
                timeout = APPROVAL_TIMEOUT
                if task is not None:
                    timeout = min(timeout, max(0, task.deadline - time.monotonic()))
                approved = await asyncio.wait_for(decision, timeout=timeout)
            except TimeoutError:
                approved = False
            return "y" if approved else "n"
        except discord.HTTPException:
            self.log.info("Discord approval could not be delivered")
            return "n"
        finally:
            self.text_approval = None
            self.phone_approval = False
            self.decision = None
            view.stop()
            if button_message is not None:
                with suppress(discord.HTTPException):
                    await button_message.edit(view=None)

    async def on_message(self, message):
        if not self.authorized(message.author, message.channel, message.guild.id if message.guild else None):
            self.log.info("ignored unauthorized Discord message")
            return
        if getattr(message, "attachments", ()):
            await self.receive_attachments(message.channel, message.attachments)
            return
        text = message.content.strip()
        if not text:
            return
        channel = message.channel
        if text.casefold() in {"yes", "no"} and (self.decision is not None or message.reference):
            self.resolve_text_approval(message, text.casefold() == "yes")
            return
        if text.casefold() in {"/stop", "/panic", "/resume"}:
            await self.send_text(channel, self.phone_control(text[1:].casefold()))
            return
        if text.casefold() == "/status":
            await self.send_text(channel, await self.status_text())
            return
        if text.casefold() == "/apps":
            await self.send_text(channel, await self.apps_text())
            return
        if " ".join(text.casefold().split()) == "/apps missing":
            await self.send_text(channel, await self.missing_apps_text())
            return
        if text.casefold() == "/reset":
            await self.reset()
            await self.send_text(channel, "Conversation reset.")
            return
        if self.turn_lock.locked():
            await self.send_text(channel, "Gwen is still working on your previous message.")
            return

        async with self.turn_lock, channel.typing():
            owner_text = text.replace(self.settings.token, "[redacted]")
            history = [*self.history, Message("user", (Text(
                "Authenticated Discord owner request:\n" + untrusted_data(owner_text)
            ),))]
            loop = asyncio.get_running_loop()
            try:
                await asyncio.to_thread(self.run_dm_turn, loop, channel, history, owner_text)
            except BrainError as exc:
                self.record_error("Brain request failed")
                await self.send_text(channel, str(exc))
            except discord.HTTPException:
                self.log.info("Discord reply could not be delivered")
            else:
                self.history = history

    async def receive_attachments(self, channel, attachments):
        async with httpx.AsyncClient(timeout=30) as client:
            for attachment in attachments:
                try:
                    data = await download_attachment(attachment, client)
                    name = await asyncio.to_thread(save_attachment, attachment.filename, data)
                except ValueError as exc:
                    await self.send_text(channel, str(exc))
                else:
                    await self.send_text(channel, f"Saved {name} ({len(data)} bytes) to GwenWorkspace/inbox.")

    async def upload_file(self, channel, filename, data):
        # An upload is fixed to the authorized DM that requested the current turn.
        if self.settings.token in filename or self.settings.token.encode() in data:
            raise ValueError("The file contains the bot token and cannot be uploaded.")
        with io.BytesIO(data) as content:
            attachment = discord.File(content, filename=filename)
            try:
                await channel.send(file=attachment)
            except discord.HTTPException:
                raise ValueError("Discord could not upload the file.") from None
            finally:
                attachment.close()

    def resolve_text_approval(self, message, approved):
        pending = self.text_approval
        reference = message.reference
        if (
            pending and message.channel.id == pending.channel_id and reference
            and reference.message_id == pending.message_id and not pending.decision.done()
        ):
            pending.decision.set_result(approved)

    def run_dm_turn(self, loop, channel, history, owner_text=""):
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

        # The owner's own words for this turn: the only source an owner-worded send may use.
        turn = owner_turn.begin(owner_text)
        handler = discord_upload.set(lambda filename, data: deliver(self.upload_file(channel, filename, data)))
        generation = self.tasks.generation
        launcher = task_launcher.set(lambda spec: self.tasks.run(
            spec, self.brain_factory(notice), registry, self.log, confirm, notice,
            generation=generation,
        ))
        try:
            brain = self.brain_factory(notice)
            self.agent_turn(brain, history, self.log, on_text=parts.append, confirm=confirm)
            flush()
        finally:
            task_launcher.reset(launcher)
            discord_upload.reset(handler)
            owner_turn.owner_turn.reset(turn)

    async def close(self):
        self.tasks.stop()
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
