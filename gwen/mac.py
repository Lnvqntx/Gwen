import platform
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .tool_data import untrusted_data, web_url

MAX_SPEAK_CHARS = 500
MAX_CLIPBOARD_CHARS = 4000
NOTIFICATION_SCRIPT = """on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run
"""


def mac_command(args, *, input_text=None, timeout=10):
    try:
        result = subprocess.run(
            args, input=input_text, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=True,
        )
    except FileNotFoundError:
        raise ValueError("This command requires macOS.") from None
    except (OSError, subprocess.SubprocessError):
        raise ValueError("The macOS command failed or timed out.") from None
    return result.stdout


def bounded_text(text, label, limit):
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > limit:
        raise ValueError(f"Provide {label} with 1–{limit} characters.")
    return text


def get_system_info():
    power = mac_command(["/usr/bin/pmset", "-g", "batt"])
    battery = re.search(r"(\d{1,3})%;\s*([^;\r\n]+)", power)
    battery_status = "unavailable"
    if battery and 0 <= int(battery[1]) <= 100:
        state = battery[2].strip().lower()
        if state not in {
            "charging", "discharging", "charged", "not charging",
            "finishing charge", "on hold", "ac attached",
        }:
            state = "charging state unavailable"
        battery_status = f"{battery[1]}% ({state})"
    free = shutil.disk_usage(Path.home()).free / (1024 ** 3)
    version = platform.mac_ver()[0] or "unavailable"
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return f"Battery: {battery_status}\nFree disk space: {free:.2f} GiB\nmacOS: {version}\nTime: {now}"


def speak(text):
    # With no text arguments, say reads the words from stdin.
    mac_command(["/usr/bin/say"], input_text=bounded_text(text, "speech text", MAX_SPEAK_CHARS), timeout=60)
    return "Spoke the text."


def open_app(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ]{0,79}", name):
        raise ValueError("Provide an app name using letters, numbers, and spaces only.")
    mac_command(["/usr/bin/open", "-a", name])
    return "Opened the app."


def open_url(url):
    mac_command(["/usr/bin/open", web_url(url)])
    return "Opened the URL."


def get_clipboard():
    text = mac_command(["/usr/bin/pbpaste"])
    content = text[:MAX_CLIPBOARD_CHARS]
    if len(text) > MAX_CLIPBOARD_CHARS:
        content += "\n[Clipboard truncated]"
    return untrusted_data(content)


def notify(title, message):
    title = bounded_text(title, "a title", 80)
    message = bounded_text(message, "a notification message", 300)
    # osascript reads the fixed program from stdin. Values arrive as argv strings.
    mac_command(["/usr/bin/osascript", "-", title, message], input_text=NOTIFICATION_SCRIPT)
    return "Displayed the notification."
