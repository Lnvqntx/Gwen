import re
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def local_zone():
    path = Path("/etc/localtime")
    try:
        name = str(path.resolve(strict=True)).split("/zoneinfo/", 1)
        if len(name) == 2:
            try:
                return ZoneInfo(name[1])
            except ZoneInfoNotFoundError:
                pass
        with path.open("rb") as file:
            return ZoneInfo.from_file(file)
    except (OSError, ValueError):
        raise ValueError("The Mac’s local timezone could not be loaded.") from None


def clock_time(value):
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", value)
    if not match:
        raise ValueError("Use a time such as 08:00 or 8 am.")
    hour, minute, suffix = match.groups()
    hour, minute = int(hour), int(minute or 0)
    if suffix:
        if not 1 <= hour <= 12:
            raise ValueError("Use a 12-hour clock with am or pm.")
        hour = hour % 12 + (12 if suffix == "pm" else 0)
    try:
        return time(hour, minute)
    except ValueError:
        raise ValueError("Enter a valid clock time.") from None


def attach_local(naive, zone):
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    if first.utcoffset() != second.utcoffset():
        raise ValueError("That time is ambiguous or skipped by a clock change. Specify an ISO time with its UTC offset.")
    return first


def resolve_time(value, *, now=None, zone=None):
    if not isinstance(value, str) or len(value) > 120:
        raise ValueError("Provide a reminder time such as ‘in 20 minutes’ or ‘tomorrow at 8 am’.")
    zone = zone or local_zone()
    now = (now or datetime.now(UTC)).astimezone(zone)
    value = value.strip()
    relative = re.fullmatch(r"in (\d{1,5}) (minute|hour|day)s?", value, re.IGNORECASE)
    if relative:
        count, unit = relative.groups()
        seconds = int(count) * {"minute": 60, "hour": 3600, "day": 86400}[unit.lower()]
        due = (now.astimezone(UTC) + timedelta(seconds=seconds)).astimezone(zone)
    elif re.match(r"\d{4}-\d{2}-\d{2}[Tt ]\d", value):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("Enter a valid ISO date and time.") from None
        due = parsed.astimezone(zone) if parsed.tzinfo else attach_local(parsed, zone)
    else:
        day, separator, clock = value.lower().partition(" at ")
        if not separator:
            day, clock = "", day.removeprefix("at ")
        clock = clock_time(clock)
        date = now.date()
        if day == "tomorrow":
            date += timedelta(days=1)
        elif day not in {"", "today"}:
            next_week = day.startswith("next ")
            weekday = day.removeprefix("next ")
            if weekday not in WEEKDAYS:
                raise ValueError("Use today, tomorrow, or a weekday before the clock time.")
            offset = (WEEKDAYS.index(weekday) - date.weekday()) % 7
            if offset == 0 and (next_week or clock <= now.time()):
                offset = 7
            date += timedelta(days=offset)
        elif not day and clock <= now.time():
            date += timedelta(days=1)
        due = attach_local(datetime.combine(date, clock), zone)
    if due.timestamp() <= now.timestamp():
        raise ValueError("Choose a time in the future.")
    return due.replace(microsecond=0)
