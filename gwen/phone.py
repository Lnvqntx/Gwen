import ipaddress
import json
import re
import shlex
import subprocess
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values

from .phone_safety import check_enabled
from .screen_privacy import check_android
from .tool_data import untrusted_data, web_url
from .workspace import MAX_TRANSFER_BYTES, read_workspace, save_workspace, workspace_parts

PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
MEDIA_KEYS = {
    "play/pause": "KEYCODE_MEDIA_PLAY_PAUSE", "next": "KEYCODE_MEDIA_NEXT",
    "previous": "KEYCODE_MEDIA_PREVIOUS", "volume up": "KEYCODE_VOLUME_UP",
    "volume down": "KEYCODE_VOLUME_DOWN",
}
PHONE_DIR = "/sdcard/Download/Gwen"
PHONE_DIR_CHECK = "test -d /sdcard/Download && test ! -L /sdcard/Download"
PUSH_SCRIPT = (
    f"{PHONE_DIR_CHECK} && mkdir -p {PHONE_DIR} && test ! -L {PHONE_DIR}"
    ' && test ! -e "$1" && test ! -L "$1" && set -C && cat > "$1"'
)
PULL_SCRIPT = (
    f"{PHONE_DIR_CHECK} && test ! -L {PHONE_DIR}"
    ' && test -f "$1" && test ! -L "$1"'
    f' && head -c {MAX_TRANSFER_BYTES + 1} "$1"'
)
PNG = b"\x89PNG\r\n\x1a\n"


STATUS_COMMANDS = {
    ("devices",),
    ("shell", "dumpsys", "battery"),
    ("shell", "dumpsys", "window"),
    ("shell", "getprop", "ro.product.model"),
    ("shell", "getprop", "ro.build.version.release"),
    ("shell", "pm", "list", "packages", "-3"),
}


class AdbError(ValueError):
    pass


class Phone:
    def __init__(self):
        settings = dotenv_values(".env", interpolate=False)
        self.adb = str(Path(settings.get("ADB_PATH") or "~/platform-tools/adb").expanduser().absolute())
        self.serial = (settings.get("PHONE_SERIAL") or "").strip()
        if self.serial and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.serial):
            raise AdbError("Check PHONE_SERIAL in .env.")

    def run(self, args, *, serial=None, data=None, timeout=12):
        if tuple(args) not in STATUS_COMMANDS:
            check_enabled()
        selector = ["-s", serial] if serial else []
        try:
            result = subprocess.run(
                [self.adb, *selector, *args], input=data, capture_output=True, timeout=timeout, check=True,
            )
        except FileNotFoundError:
            raise AdbError("ADB is missing. Set ADB_PATH to the Android platform-tools adb binary.") from None
        except subprocess.TimeoutExpired:
            raise AdbError("ADB timed out. Check that the phone is awake and reachable.") from None
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or b"").lower()
            if b"unauthorized" in stderr:
                raise AdbError("Android is unauthorized. Unlock the phone and approve the debugging prompt.") from None
            if b"offline" in stderr or b"not found" in stderr:
                raise AdbError("Android is offline or disconnected. Check the USB or Wi-Fi connection.") from None
            raise AdbError("The Android command failed. Check the connection and requested file or app.") from None
        except OSError:
            raise AdbError("ADB could not start. Check the configured binary.") from None
        return result.stdout

    def device(self):
        devices = {}
        for line in self.run(["devices"]).decode(errors="replace").splitlines():
            fields = line.split("\t", 1)
            if len(fields) == 2 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", fields[0]):
                devices[fields[0]] = fields[1].strip()
        if not self.serial and len(devices) > 1:
            raise AdbError("Multiple Android devices found. Set PHONE_SERIAL in .env.")
        serial = self.serial or next(iter(devices), "")
        state = devices.get(serial)
        if state == "unauthorized":
            raise AdbError("Android is unauthorized. Unlock the phone and approve the debugging prompt.")
        if state == "offline":
            raise AdbError("Android is offline. Reconnect it and try again.")
        if state != "device":
            raise AdbError("No authorized Android phone is connected.")
        return serial


    def foreground(self, serial):
        output = self.run(["shell", "dumpsys", "window"], serial=serial).decode(errors="replace")
        focus_lines = [line for line in output.splitlines() if "mCurrentFocus=" in line]
        packages = set()
        for line in focus_lines:
            match = re.fullmatch(
                r"\s*mCurrentFocus=Window\{[^{}]*?\s+u\d+\s+([^/\s{}]+)/[^{}]+\}\s*",
                line,
            )
            if not match or not PACKAGE.fullmatch(match[1]):
                raise AdbError("Could not verify the foreground Android app.")
            packages.add(match[1])
        if len(packages) != 1:
            raise AdbError("Could not verify a single foreground Android app.")
        return packages.pop()


def screen_source():
    check_enabled()
    phone = Phone()
    serial = phone.device()
    package = phone.foreground(serial)
    check_android(package)

    def guard():
        check_enabled()
        current = phone.foreground(serial)
        check_android(current)
        if current != package:
            raise AdbError("The Android foreground app changed. Request a new capture.")

    guard.package = package
    return phone, serial, guard


def battery_label(output):
    fields = {}
    for line in output.decode(errors="replace").splitlines():
        name, _, value = line.strip().partition(":")
        fields[name] = value.strip()
    level = fields.get("level", "")
    scale = fields.get("scale", "100")
    percentage = "unavailable"
    if re.fullmatch(r"[0-9]{1,6}", level) and re.fullmatch(r"[0-9]{1,6}", scale):
        if 0 <= int(level) <= int(scale) and int(scale):
            percentage = f"{round(100 * int(level) / int(scale))}%"
    state = {"2": "charging", "3": "discharging", "4": "not charging", "5": "full"}.get(
        fields.get("status"), "charging state unavailable",
    )
    return f"{percentage} ({state})"


def status(*, details=False):
    try:
        phone = Phone()
        serial = phone.device()
    except AdbError as exc:
        return str(exc)
    try:
        battery = battery_label(phone.run(["shell", "dumpsys", "battery"], serial=serial))
        if not details:
            return f"Connected. Battery: {battery}"
        model = phone.run(["shell", "getprop", "ro.product.model"], serial=serial).decode(errors="replace")
        version = phone.run(["shell", "getprop", "ro.build.version.release"], serial=serial).decode(errors="replace")
        return f"Connected. Battery: {battery}\nModel: {model.strip()[:120]}\nAndroid: {version.strip()[:60]}"
    except AdbError as exc:
        return f"Phone details unavailable. {exc}"


def phone_status():
    return untrusted_data(status(details=True))


def list_phone_apps():
    phone = Phone()
    output = phone.run(["shell", "pm", "list", "packages", "-3"], serial=phone.device())
    packages = []
    for line in output.decode(errors="replace").splitlines():
        name = line.strip().removeprefix("package:")
        if line.startswith("package:") and PACKAGE.fullmatch(name):
            packages.append(name)
    names = sorted(set(packages))
    result = "\n".join(names[:300]) or "No third-party packages found."
    if len(names) > 300:
        result += "\n[More packages omitted]"
    return untrusted_data(result)


def phone_connect(address):
    if not isinstance(address, str) or not re.fullmatch(r"[0-9.]{7,15}:[0-9]{1,5}", address):
        raise ValueError("Provide a private IPv4 address and port, such as 192.168.1.20:37123.")
    host, port = address.split(":")
    try:
        ip = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        raise ValueError("Provide a valid private IPv4 address.") from None
    if not 1 <= int(port) <= 65535 or not any(ip in network for network in PRIVATE_NETWORKS):
        raise ValueError("Use a private IPv4 address and a port from 1 to 65535.")
    reply = Phone().run(["connect", f"{ip}:{int(port)}"]).decode(errors="replace").strip()
    if not reply.startswith(("connected to ", "already connected to ")):
        raise AdbError("Could not connect. Pair the phone and use its current wireless debugging port.")
    return "ADB connected to the phone."


def resolve_app(app):
    if not isinstance(app, str) or not app or len(app) > 120:
        raise ValueError("Choose an app from gwen/phone_apps.json.")
    try:
        names = json.loads(Path(__file__).with_name("phone_apps.json").read_text(encoding="utf-8"))
        if not isinstance(names, dict) or any(
            not isinstance(package, str) or not PACKAGE.fullmatch(package) for package in names.values()
        ):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError("Check the app allowlist in gwen/phone_apps.json.") from None
    package = next((value for key, value in names.items() if key.casefold() == app.casefold() or value == app), None)
    if package is None:
        raise ValueError("That app is not in gwen/phone_apps.json.")
    return package


def phone_open_app(app):
    package = resolve_app(app)
    phone = Phone()
    # Resolve only the allowlisted package's launcher activity via the system intent.
    output = phone.run(
        ["shell", "am", "start", "-a", "android.intent.action.MAIN",
         "-c", "android.intent.category.LAUNCHER", "-p", package], serial=phone.device(),
    )
    if b"Error:" in output:
        raise AdbError("The app does not have an available launcher activity.")
    return "Opened the allowlisted app on Android."


def phone_open_url(url):
    url = web_url(url)
    phone = Phone()
    # ADB joins remote argv before Android's shell sees it. Quote the one data operand.
    output = phone.run(
        ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", shlex.quote(url)],
        serial=phone.device(),
    )
    if b"Error:" in output:
        raise AdbError("Android could not open the URL.")
    return "Opened the URL on Android."


def phone_media(action):
    if not isinstance(action, str) or action not in MEDIA_KEYS:
        raise ValueError("Choose play/pause, next, previous, volume up, or volume down.")
    phone = Phone()
    phone.run(["shell", "input", "keyevent", MEDIA_KEYS[action]], serial=phone.device())
    return "Sent the media key to Android."


def phone_screenshot():
    phone, serial, guard = screen_source()
    data = phone.run(["exec-out", "screencap", "-p"], serial=serial)
    guard()
    if not data.startswith(PNG):
        raise AdbError("The phone did not return a PNG screenshot.")
    name = f"screen-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.png"
    save_workspace(name, data, folder=("phone",))
    return f"Saved screenshot to GwenWorkspace/phone/{name}."


def remote_name(filename):
    if len(workspace_parts(filename)) != 1:
        raise ValueError("Use a single filename inside Android Download/Gwen.")
    return shlex.quote(f"{PHONE_DIR}/{filename}")


def phone_push_file(filename, phone_filename=None):
    path = remote_name(phone_filename if phone_filename is not None else workspace_parts(filename)[-1])
    data = read_workspace(filename)
    phone = Phone()
    phone.run(["shell", "-T", "sh", "-c", shlex.quote(PUSH_SCRIPT), "gwen", path],
              serial=phone.device(), data=data, timeout=45)
    return "Copied the workspace file to Android Download/Gwen."


def phone_pull_file(filename):
    path = remote_name(filename)
    phone = Phone()
    data = phone.run(["shell", "-T", "sh", "-c", shlex.quote(PULL_SCRIPT), "gwen", path],
                     serial=phone.device(), timeout=45)
    try:
        save_workspace(filename, data, folder=("phone",))
    except FileExistsError:
        raise ValueError("That file already exists in GwenWorkspace/phone.") from None
    return untrusted_data(f"Saved {len(data)} bytes to GwenWorkspace/phone/{filename}.")
