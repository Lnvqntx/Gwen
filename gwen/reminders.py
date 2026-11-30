import asyncio
from datetime import UTC, datetime, time, timedelta
from html import unescape

from . import storage
from .mac import get_system_info
from .reminder_time import local_zone, resolve_time
from .search import get_weather
from .tool_data import untrusted_data


def prepare_reminder(text, when):
    storage.validate_text(text, storage.MAX_REMINDER_BYTES)
    due = resolve_time(when)
    stamp = due.isoformat(sep=" ", timespec="seconds")
    return {"text": text, "due": int(due.timestamp())}, f"Scheduled for {stamp} ({due.tzname()})."


def set_reminder(text, due):
    if due <= datetime.now(UTC).timestamp():
        raise ValueError("That time passed before approval. Request a new reminder time.")
    item_id = storage.add_item("reminders", storage.MAX_REMINDERS, text, due=due)
    return f"Saved reminder {item_id}."


def format_reminders(rows, zone):
    return "\n".join(
        f"{item_id}: {datetime.fromtimestamp(due, zone).isoformat(sep=' ', timespec='minutes')} — {text}"
        for item_id, due, text in rows
    ) or "No pending reminders."


def list_reminders():
    return untrusted_data(format_reminders(storage.reminders(), local_zone()))


def late_note(seconds):
    if seconds <= 0:
        return ""
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    amount = f"{days}d {hours}h" if days else f"{hours}h {minutes}m" if hours else f"{minutes}m" if minutes else f"{seconds}s"
    return f" (late by {amount})"


class Scheduler:
    def __init__(self, brief_time=None, city=""):
        self.brief_time = brief_time
        self.city = city

    def due(self, now):
        return storage.reminders(before=int(now.timestamp()), limit=10)

    def brief(self, now):
        if self.brief_time is None or now.time() < self.brief_time:
            return None
        date = now.date().isoformat()
        if storage.get_state("morning_brief") == date:
            return None
        midnight = datetime.combine(now.date(), time.min, tzinfo=now.tzinfo)
        next_midnight = midnight + timedelta(days=1)
        entries = storage.reminders_today(int(midnight.timestamp()), int(next_midnight.timestamp()))
        lines = [f"Morning brief — {now:%A, %d %B %Y}"]
        if self.city:
            try:
                weather = get_weather(self.city)
                # This brief is sent directly to the owner and never goes through the model.
                weather = weather.removeprefix("<untrusted_data>\n").removesuffix("\n</untrusted_data>")
                lines.append(unescape(weather))
            except ValueError:
                lines.append("Weather unavailable.")
        if entries:
            lines.append("Today’s reminders:")
            lines.extend(
                f"{datetime.fromtimestamp(due, now.tzinfo):%H:%M} — {text}"
                + (" (delivered)" if delivered else "")
                for _, due, text, delivered in entries[:10]
            )
            if len(entries) > 10:
                lines.append(f"Plus {len(entries) - 10} more reminders.")
        else:
            lines.append("No reminders for today.")
        try:
            lines.append(get_system_info().splitlines()[0])
        except (ValueError, OSError):
            lines.append("Battery unavailable.")
        return date, "\n".join(lines)

    async def tick(self, now, send):
        rows = await asyncio.to_thread(self.due, now)
        for item_id, due, text in rows:
            late = late_note(int(now.timestamp()) - due)
            await send(f"Reminder{late}: {text}")
            await asyncio.to_thread(storage.mark_delivered, item_id)
        brief = await asyncio.to_thread(self.brief, now)
        if brief is not None:
            day, text = brief
            await send(text)
            await asyncio.to_thread(storage.set_state, "morning_brief", day)
