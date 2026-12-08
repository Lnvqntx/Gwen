import json
import platform
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values

from . import app_policy
from .tool_data import untrusted_data, web_url

MAX_SPEAK_CHARS = 500
MAX_CLIPBOARD_CHARS = 4000
NOTIFICATION_SCRIPT = """on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run
"""


class MacCommandError(ValueError):
    def __init__(self, stderr):
        super().__init__("The macOS command failed or timed out.")
        self.stderr = stderr


def mac_command(args, *, input_text=None, timeout=10):
    try:
        result = subprocess.run(
            args, input=input_text, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=True,
        )
    except FileNotFoundError:
        raise ValueError("This command requires macOS.") from None
    except subprocess.CalledProcessError as exc:
        raise MacCommandError(exc.stderr or "") from None
    except (OSError, subprocess.SubprocessError):
        raise ValueError("The macOS command failed or timed out.") from None
    return result.stdout


def bounded_text(text, label, limit):
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > limit:
        raise ValueError(f"Provide {label} with 1–{limit} characters.")
    return text


def battery_info():
    power = mac_command(["/usr/bin/pmset", "-g", "batt"])
    battery = re.search(r"(\d{1,3})%;\s*([^;\r\n]+)", power)
    if battery and 0 <= int(battery[1]) <= 100:
        state = battery[2].strip().lower()
        if state not in {
            "charging", "discharging", "charged", "not charging",
            "finishing charge", "on hold", "ac attached",
        }:
            state = "charging state unavailable"
        return int(battery[1]), state
    return None, "unavailable"


def get_system_info():
    percent, state = battery_info()
    battery_status = "unavailable" if percent is None else f"{percent}% ({state})"
    free = shutil.disk_usage(Path.home()).free / (1024 ** 3)
    version = platform.mac_ver()[0] or "unavailable"
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return f"Battery: {battery_status}\nFree disk space: {free:.2f} GiB\nmacOS: {version}\nTime: {now}"


def voice_names():
    output = mac_command(["/usr/bin/say", "-v", "?"])
    names = re.findall(r"^(.+?)\s+[a-z]{2,3}_[A-Za-z0-9_]+\s+#", output, re.MULTILINE)
    return names


def list_voices():
    names = voice_names()
    return untrusted_data("\n".join(names[:200]) or "No installed voices found.")


def pronounce(text):
    path = Path(__file__).with_name("pronunciations.json")
    try:
        mapping = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(mapping, dict) or any(
            not word or not isinstance(value, str) for word, value in mapping.items()
        ):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError("Check gwen/pronunciations.json for a valid pronunciation map.") from None
    if mapping:
        words = "|".join(re.escape(word) for word in sorted(mapping, key=len, reverse=True))
        text = re.sub(rf"(?<!\w)(?:{words})(?!\w)", lambda match: mapping[match[0]], text)
    return bounded_text(text, "speech text after pronunciation substitutions", MAX_SPEAK_CHARS * 2)


def speak(text):
    text = pronounce(bounded_text(text, "speech text", MAX_SPEAK_CHARS))
    # Keep say's embedded speech commands out of otherwise plain speech.
    text = text.replace("[[", "[ [")
    voice = dotenv_values(".env", interpolate=False).get("GWEN_VOICE") or "Serena"
    installed = voice in voice_names()
    args = ["/usr/bin/say", "-v", voice] if installed else ["/usr/bin/say"]
    mac_command(args, input_text=text, timeout=60)
    return "Spoke the text." if installed else "Configured voice unavailable. Used the default voice."


def app_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ]{0,79}", name):
        raise ValueError("Provide an app name using letters, numbers, and spaces only.")
    return name


def open_app(name):
    mac_command(["/usr/bin/open", "-a", app_name(name)])
    return "Opened the app."


def prepare_open_app(name):
    entry = app_policy.resolve_mac(name)
    if entry is None:
        # Unknown apps keep the approval prompt and the strict name check.
        entry = app_policy.AppEntry(app_name(name), app_name(name), "ask", False)
    mode = "auto" if entry.auto else "ask"
    return {"app": entry}, f"App: {entry.name}. App policy: {mode}."


def open_app_entry(app):
    if not isinstance(app, app_policy.AppEntry) or not app_policy.MAC_APP.fullmatch(app.target):
        raise ValueError("Choose an app from your app policy.")
    mac_command(["/usr/bin/open", "-a", app.target])
    return f"Opened {app.name}."


def open_url(url):
    url = web_url(url)
    browser = dotenv_values(".env", interpolate=False).get("BROWSER_APP") or "Google Chrome"
    try:
        mac_command(["/usr/bin/open", "-a", app_name(browser), url])
    except MacCommandError as exc:
        if "unable to find application named" not in exc.stderr.casefold():
            raise
        mac_command(["/usr/bin/open", url])
        return "Configured browser is not installed. Opened the URL in the default browser."
    return "Opened the URL in the configured browser."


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
