import ipaddress
import json
import os
import re
import shlex
import subprocess
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values

from . import app_policy
from .phone_safety import check_enabled, is_panicked
from .screen_privacy import check_android
from .tool_data import untrusted_data, web_url
from .workspace import MAX_TRANSFER_BYTES, read_workspace, save_workspace, workspace_parts

PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))
PACKAGE = app_policy.PACKAGE
MEDIA_KEYS = {
    "play/pause": "KEYCODE_MEDIA_PLAY_PAUSE", "next": "KEYCODE_MEDIA_NEXT",
    "previous": "KEYCODE_MEDIA_PREVIOUS", "volume up": "KEYCODE_VOLUME_UP",
    "volume down": "KEYCODE_VOLUME_DOWN",
}
# Friendly words the owner (or the model) may use for a media key.
MEDIA_ALIASES = {
    "play": "play/pause", "pause": "play/pause", "toggle": "play/pause", "play/pause": "play/pause",
    "play pause": "play/pause", "next": "next", "skip": "next", "previous": "previous", "back": "previous",
    "louder": "volume up", "volume up": "volume up", "quieter": "volume down", "volume down": "volume down",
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
    ("shell", "getprop", "ro.serialno"),
    ("shell", "pm", "list", "packages", "-3"),
}
SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
ADDRESS = re.compile(r"([0-9]{1,3}(?:\.[0-9]{1,3}){3}):([0-9]{1,5})")
MDNS_INSTANCE = re.compile(r"adb-[A-Za-z0-9_.-]{1,120}")
MDNS_CONNECT = re.compile(r"_adb-tls-connect\._tcp\.?")
MDNS_TRANSPORT = re.compile(r"(adb-[A-Za-z0-9_.-]{1,120})\._adb-tls-connect\._tcp\.?")

TIMEOUT_HINT = (
    " If this keeps happening over Wi-Fi, turn on Developer options → Disable adb authorization timeout."
)
UNAUTHORIZED = "Android is unauthorized. Unlock the phone and approve the debugging prompt." + TIMEOUT_HINT
AUTH_EXPIRED = (
    "Your phone no longer trusts this Mac: its ADB authorization expired. Unlock the phone and approve the "
    "debugging prompt, or pair again under Developer options → Wireless debugging → Pair device with pairing code. "
    "To keep it from expiring, turn on Developer options → Disable adb authorization timeout."
)
WIRELESS_OFF = (
    "The phone refused the connection, so Wireless debugging is probably off or restarting. "
    "On the phone, turn on Developer options → Wireless debugging."
)
OTHER_NETWORK = (
    "The phone could not be reached. It is probably on a different network: "
    "put the Mac and phone on the same Wi-Fi and try again."
)
PUBLIC_NETWORK = (
    "Your phone is advertising a non-private address, so it is on a network Gwen will not use. "
    "Put the Mac and phone on the same home Wi-Fi and try again."
)
NOT_FOUND = (
    "No phone is connected and Gwen could not find your saved phone on the network (mDNS). "
    "Check that the phone is awake, Developer options → Wireless debugging is on, and both devices are "
    "on the same Wi-Fi. Or connect a USB cable."
)
MDNS_UNAVAILABLE = (
    "No phone is connected and ADB's network discovery (mDNS) is unavailable. Update platform-tools, "
    "connect a USB cable, or use phone_connect with the address on the Wireless debugging screen."
)
NOT_FOUND_CONFIGURED = (
    "The phone in PHONE_SERIAL is not connected and Gwen could not find it on the network (mDNS). "
    "Check that the phone is awake, Developer options → Wireless debugging is on, and the Mac and phone "
    "are on the same Wi-Fi. Or connect a USB cable."
)
UNKNOWN_DEVICE = "The device that answered is not your phone, so Gwen disconnected it."
OFFLINE = "Android is offline or disconnected. Check the USB or Wi-Fi connection."
LAUNCHER = "android.intent.category.LAUNCHER"


def launch_command(package):
    """The fixed `am start` launch for one policy package."""
    return ["shell", "am", "start", "-a", "android.intent.action.MAIN", "-c", LAUNCHER, "-p", package]


def monkey_command(package):
    """The one allowed monkey use: a single launcher event for one policy package."""
    return ["shell", "monkey", "-p", package, "-c", LAUNCHER, "1"]


# Fixed, read-only package queries. No argument of either comes from the model or the screen.
HOME_COMMAND = [
    "shell", "cmd", "package", "resolve-activity", "--brief",
    "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME",
]
LAUNCHABLE_COMMAND = [
    "shell", "cmd", "package", "query-activities", "--brief",
    "-a", "android.intent.action.MAIN", "-c", LAUNCHER,
]


def check_command(args):
    # monkey can inject arbitrary input, so only the fixed launcher fallback is allowed.
    if "monkey" in args and not (
        len(args) == 7 and PACKAGE.fullmatch(args[3]) and list(args) == monkey_command(args[3])
    ):
        raise AdbError("This adb command is not allowed.")
    # `cmd package` can change state; only the two fixed queries above are allowed.
    if "cmd" in args and list(args) not in (HOME_COMMAND, LAUNCHABLE_COMMAND):
        raise AdbError("This adb command is not allowed.")


# PHONE_SERIAL (normalized) -> the private ip:port Gwen connected for it in this process.
recovered = {}


def transport_key(serial):
    """adb may list an mDNS transport with or without a trailing dot."""
    return serial.removesuffix(".") if MDNS_TRANSPORT.fullmatch(serial) else serial


def mdns_hardware(serial):
    """The hardware serial in an adb-<serial>-<suffix>._adb-tls-connect._tcp name, or None."""
    transport = MDNS_TRANSPORT.fullmatch(serial)
    hardware = transport[1][4:].rpartition("-")[0] if transport else ""
    return hardware if SERIAL.fullmatch(hardware) and not ADDRESS.fullmatch(hardware) else None


def configured_hardware(serial):
    """The hardware serial that PHONE_SERIAL names, or None for an ip:port."""
    if ADDRESS.fullmatch(serial):
        return None
    if MDNS_TRANSPORT.fullmatch(serial):
        return mdns_hardware(serial)
    return serial


class AdbError(ValueError):
    pass


class NoDevice(AdbError):
    pass


def identity_path():
    return Path.home() / ".gwen" / "phone.json"


def load_identity():
    """The phone Gwen may reconnect to on its own, or None."""
    try:
        path = identity_path()
        if path.is_symlink():
            return None
        identity = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(identity, dict) or not isinstance(identity.get("serial"), str):
        return None
    mdns = identity.get("mdns")
    if not SERIAL.fullmatch(identity["serial"]) or ADDRESS.fullmatch(identity["serial"]):
        return None
    if mdns is not None and (not isinstance(mdns, str) or not MDNS_INSTANCE.fullmatch(mdns)):
        return None
    return {"serial": identity["serial"], "mdns": mdns}


def save_identity(serial, mdns=None):
    path = identity_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    data = json.dumps({"serial": serial, "mdns": mdns}).encode()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "wb") as file:
        file.write(data)


def private_endpoint(address):
    """Return a normalized private IPv4 ip:port, or None."""
    match = ADDRESS.fullmatch(address) if isinstance(address, str) else None
    if not match:
        return None
    try:
        ip = ipaddress.IPv4Address(match[1])
    except ipaddress.AddressValueError:
        return None
    port = int(match[2])
    if not 1 <= port <= 65535 or not any(ip in network for network in PRIVATE_NETWORKS):
        return None
    return f"{ip}:{port}"


def parse_mdns(output):
    """(instance, address) pairs for adb's TLS connect services."""
    services = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 3 and MDNS_INSTANCE.fullmatch(fields[0]) and MDNS_CONNECT.fullmatch(fields[1]):
            services.append((fields[0], fields[2]))
    return services


def is_wireless(serial):
    return bool(ADDRESS.fullmatch(serial) or MDNS_TRANSPORT.fullmatch(serial))


def connection_mode(serial):
    return "wifi" if is_wireless(serial) else "usb"


def connect_error(reply):
    text = reply.casefold()
    if "authenticate" in text or "unauthorized" in text:
        return AUTH_EXPIRED
    if "refused" in text:
        return WIRELESS_OFF
    if any(word in text for word in ("no route", "unreachable", "timed out", "timeout")):
        return OTHER_NETWORK
    return "Could not connect. Check that Wireless debugging is on and the phone was paired with this Mac."


class Phone:
    def __init__(self):
        settings = dotenv_values(".env", interpolate=False)
        self.adb = str(Path(settings.get("ADB_PATH") or "~/platform-tools/adb").expanduser().absolute())
        self.serial = (settings.get("PHONE_SERIAL") or "").strip()
        if self.serial and not SERIAL.fullmatch(self.serial):
            raise AdbError("Check PHONE_SERIAL in .env.")
        reconnect = (settings.get("PHONE_AUTO_RECONNECT") or "true").strip().lower()
        if reconnect not in ("true", "false"):
            raise AdbError("Set PHONE_AUTO_RECONNECT to true or false.")
        self.auto_reconnect = reconnect == "true"

    def run(self, args, *, serial=None, data=None, timeout=12):
        check_command(args)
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
                raise AdbError(UNAUTHORIZED) from None
            if b"offline" in stderr or b"not found" in stderr:
                raise AdbError(OFFLINE) from None
            raise AdbError("The Android command failed. Check the connection and requested file or app.") from None
        except OSError:
            raise AdbError("ADB could not start. Check the configured binary.") from None
        return result.stdout

    def raw(self, args, *, serial=None, timeout=15):
        """Run a fixed adb command and return (exit code, combined output) for diagnosis."""
        check_command(args)
        selector = ["-s", serial] if serial else []
        try:
            result = subprocess.run([self.adb, *selector, *args], capture_output=True, timeout=timeout)
        except FileNotFoundError:
            raise AdbError("ADB is missing. Set ADB_PATH to the Android platform-tools adb binary.") from None
        except subprocess.TimeoutExpired:
            raise AdbError(OTHER_NETWORK if args[0] == "connect" else "ADB timed out.") from None
        except OSError:
            raise AdbError("ADB could not start. Check the configured binary.") from None
        output = b"".join(part for part in (result.stdout, result.stderr) if isinstance(part, bytes))
        return result.returncode, output.decode(errors="replace")

    def connect(self, endpoint):
        check_enabled()
        _, reply = self.raw(["connect", endpoint])
        if not reply.strip().startswith(("connected to ", "already connected to ")):
            raise AdbError(connect_error(reply))

    def devices(self):
        devices = {}
        for line in self.run(["devices"]).decode(errors="replace").splitlines():
            fields = line.split("\t", 1)
            if len(fields) == 2 and SERIAL.fullmatch(fields[0]):
                devices[fields[0]] = fields[1].strip()
        return devices

    def hardware_serial(self, serial):
        value = self.run(["shell", "getprop", "ro.serialno"], serial=serial).decode(errors="replace").strip()
        return value if SERIAL.fullmatch(value) and not ADDRESS.fullmatch(value) else None

    def select(self, devices):
        if self.serial:
            return self.select_configured(devices)
        ready = sorted(serial for serial, state in devices.items() if state == "device")
        if not ready:
            if "unauthorized" in devices.values():
                raise AdbError(UNAUTHORIZED)
            if "offline" in devices.values():
                raise NoDevice("Android is offline. Reconnect it and try again.")
            raise NoDevice("No authorized Android phone is connected.")
        if len(ready) == 1:
            return ready[0]
        # The same phone can be attached over USB and Wi-Fi at once. Prefer USB.
        identities = {self.hardware_serial(serial) for serial in ready}
        if len(identities) != 1 or None in identities:
            raise AdbError("Multiple Android devices found. Set PHONE_SERIAL in .env.")
        return next((serial for serial in ready if not is_wireless(serial)), ready[0])

    def select_configured(self, devices):
        """Use PHONE_SERIAL, or another transport proven to be the same phone. Never another device."""
        wanted = transport_key(self.serial)
        listed = {transport_key(serial): (serial, state) for serial, state in devices.items()}
        serial, state = listed.get(wanted, (None, None))
        if state == "device":
            return serial
        hardware = configured_hardware(self.serial)
        if hardware is not None:
            # The same phone over USB (its serial is the hardware serial) or over another Wi-Fi
            # transport. Wireless candidates are checked with ro.serialno before use.
            usb = [s for s, st in devices.items() if st == "device" and s == hardware]
            wireless = [
                s for s, st in devices.items() if st == "device" and s != serial and (
                    s == recovered.get(wanted) or mdns_hardware(s) == hardware
                )
            ]
            if usb:
                return usb[0]
            for candidate in wireless:
                try:
                    if self.hardware_serial(candidate) == hardware:
                        return candidate
                except AdbError:
                    continue
        # Recovery runs only when the configured serial is missing, not when adb lists it in another state.
        if state == "unauthorized":
            raise AdbError(UNAUTHORIZED)
        if state is not None:
            raise AdbError("Android is offline. Reconnect it and try again.")
        raise NoDevice("The phone in PHONE_SERIAL is not connected.")

    def device(self):
        try:
            serial = self.select(self.devices())
        except NoDevice:
            if not self.auto_reconnect or is_panicked():
                raise
            if self.serial:
                self.recover_configured()
            else:
                identity = load_identity()
                if identity is None:
                    raise
                self.reconnect(identity)
            serial = self.select(self.devices())
        self.remember(serial)
        return serial

    def recover_configured(self):
        """One quiet recovery for PHONE_SERIAL: find its mDNS service and adb connect it. Never pairs."""
        wanted = transport_key(self.serial)
        instance = MDNS_TRANSPORT.fullmatch(wanted)
        hardware = configured_hardware(self.serial)
        address = private_endpoint(self.serial)
        if hardware is None and address is None:
            # Without a hardware serial to verify against, only a configured private ip:port may connect.
            raise NoDevice("The phone in PHONE_SERIAL is not connected, and Gwen cannot verify that name to reconnect.")

        def matches(name, endpoint):
            if instance:
                return name.casefold() == instance[1].casefold()
            if address:
                return private_endpoint(endpoint) == address
            return name.startswith(f"adb-{hardware}-")

        endpoint = self.recover(matches, hardware, NOT_FOUND_CONFIGURED)
        recovered[wanted] = endpoint
        return endpoint

    def reconnect(self, identity):
        """Reconnect over Wi-Fi to the saved phone only. Pairing stays manual."""
        prefix = f"adb-{identity['serial']}-"
        return self.recover(
            lambda name, endpoint: name == identity["mdns"] or name.startswith(prefix), identity["serial"], NOT_FOUND,
        )

    def recover(self, matches, hardware, not_found):
        code, output = self.raw(["mdns", "services"])
        if code != 0:
            raise AdbError(MDNS_UNAVAILABLE)
        addresses = [address for name, address in parse_mdns(output) if matches(name, address)]
        if not addresses:
            raise AdbError(not_found)
        endpoints = [endpoint for endpoint in dict.fromkeys(map(private_endpoint, addresses)) if endpoint]
        if not endpoints:
            raise AdbError(PUBLIC_NETWORK)
        # One attempt: the first private endpoint advertised for this phone.
        endpoint = endpoints[0]
        self.connect(endpoint)
        try:
            # A configured ip:port has no hardware serial to check; the address itself is what was configured.
            verified = hardware is None or self.hardware_serial(endpoint) == hardware
        except AdbError as exc:
            verified, error = False, AdbError(AUTH_EXPIRED if "unauthorized" in str(exc) else str(exc))
        else:
            error = AdbError(UNKNOWN_DEVICE)
        if verified:
            return endpoint
        self.raw(["disconnect", endpoint])
        raise error

    def remember(self, serial):
        """Save the first authorized phone so Gwen can find it on Wi-Fi later."""
        if os.path.lexists(identity_path()):
            return
        try:
            transport = MDNS_TRANSPORT.fullmatch(serial)
            if transport:
                hardware, mdns = mdns_hardware(serial), transport[1]
            elif ADDRESS.fullmatch(serial):
                hardware, mdns = self.hardware_serial(serial), None
            else:
                hardware, mdns = serial, None
            if hardware and SERIAL.fullmatch(hardware) and not ADDRESS.fullmatch(hardware):
                save_identity(hardware, mdns)
        except (OSError, AdbError):
            pass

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
        connected = f"Connected over {'Wi-Fi' if is_wireless(serial) else 'USB'} ({connection_mode(serial)}). Battery: {battery}"
        if not details:
            return connected
        model = phone.run(["shell", "getprop", "ro.product.model"], serial=serial).decode(errors="replace")
        version = phone.run(["shell", "getprop", "ro.build.version.release"], serial=serial).decode(errors="replace")
        return f"{connected}\nModel: {model.strip()[:120]}\nAndroid: {version.strip()[:60]}"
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
    endpoint = private_endpoint(address)
    if endpoint is None:
        raise ValueError("Use a private IPv4 address and a port from 1 to 65535.")
    Phone().connect(endpoint)
    return "ADB connected to the phone."


def resolve_app(app):
    return app_policy.resolve_phone(app).package


def prepare_open_app(app):
    entry = app_policy.resolve_phone(app)
    mode = "auto" if entry.auto else "ask"
    return {"app": entry}, f"App: {entry.name} ({entry.package}). App policy: {mode}."


def launch_failure(output):
    """A fixed, sanitised reason for a failed launch. Never echoes phone output."""
    text = output.casefold()
    if "unauthorized" in text:
        return UNAUTHORIZED
    if any(word in text for word in ("offline", "device not found", "no devices", "closed")):
        return OFFLINE
    if any(word in text for word in ("no activities found", "monkey aborted", "unable to resolve", "does not exist")):
        return "Android found no launcher activity for it. It may not be installed, or it may be disabled."
    return "ADB failed while launching it."


def open_app_entry(app):
    if not isinstance(app, app_policy.AppEntry) or not PACKAGE.fullmatch(app.package):
        raise ValueError("Choose an app from your app policy.")
    failed = f"Could not open {app.name} ({app.package}):"
    check_enabled()
    phone = Phone()
    try:
        serial = phone.device()
    except AdbError as exc:
        raise AdbError(f"{failed} the phone is not reachable. {exc}") from None
    # Resolve only the policy package's launcher activity via the system intent.
    code, output = phone.raw(launch_command(app.package), serial=serial)
    if code == 0 and "error" not in output.casefold():
        return f"Opened {app.name}."
    if code != 0 and launch_failure(output) in (UNAUTHORIZED, OFFLINE):
        raise AdbError(f"{failed} {launch_failure(output)}")
    # Some apps (Instagram, for one) cannot be resolved by `am start -p`; monkey finds their launcher.
    check_enabled()
    code, output = phone.raw(monkey_command(app.package), serial=serial)
    folded = output.casefold()
    if code == 0 and "events injected: 1" in folded and "aborted" not in folded and "error" not in folded:
        return f"Opened {app.name}."
    raise AdbError(f"{failed} {launch_failure(output)}")


def phone_open_app(app):
    return open_app_entry(app_policy.resolve_phone(app))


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


def media_action(action):
    """Normalise a media alias (play, skip, louder...) to one of MEDIA_KEYS."""
    folded = " ".join(action.casefold().split()) if isinstance(action, str) else ""
    if folded not in MEDIA_ALIASES:
        raise ValueError(
            "Unknown media action. Use play, pause, toggle, next, skip, previous, back, louder, quieter, "
            "volume up, or volume down."
        )
    return MEDIA_ALIASES[folded]


def phone_media(action):
    action = media_action(action)
    phone = Phone()
    phone.run(["shell", "input", "keyevent", MEDIA_KEYS[action]], serial=phone.device())
    return f"Sent {action} to Android."


def home_launcher(phone, serial):
    """The default home launcher package, or None. Runs only the fixed HOME_COMMAND."""
    output = phone.run(HOME_COMMAND, serial=serial)
    if not isinstance(output, bytes):
        return None
    lines = [line.strip() for line in output.decode(errors="replace").splitlines() if line.strip()]
    package, _, activity = (lines[-1] if lines else "").partition("/")
    # "android/...ResolverActivity" means no default launcher is chosen.
    if not activity or package == "android" or not PACKAGE.fullmatch(package):
        return None
    return package


def launchable_packages():
    """Packages with a launcher activity (read-only fixed query)."""
    phone = Phone()
    output = phone.run(LAUNCHABLE_COMMAND, serial=phone.device(), timeout=20)
    packages = set()
    for line in output.decode(errors="replace").splitlines():
        package, _, activity = line.strip().partition("/")
        if activity and PACKAGE.fullmatch(package):
            packages.add(package)
    return sorted(packages)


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
