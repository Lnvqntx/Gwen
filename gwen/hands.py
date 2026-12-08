import json
import re
import shlex
import time
from contextvars import ContextVar
from dataclasses import dataclass

from . import phone_eyes
from .phone import Phone
from .phone_safety import check_enabled
from .screen_privacy import blocklist, check_android
from .tool_data import untrusted_data

task_guard = ContextVar("task_guard", default=None)
step_snapshot = ContextVar("step_snapshot", default=None)
step_applied = ContextVar("step_applied", default=None)
TYPING = re.compile(r"[A-Za-z0-9 .,_!?\-:@+'/()]{1,200}")
PRIVATE_FIELD = re.compile(r"otp|pin|cvv|cvc|card|password|passcode|verification.?code", re.I)
SNAPSHOT_TTL = 30


def permits_actions(package=None):
    check_enabled()
    guard = task_guard.get()
    if guard:
        guard(package)
    if package is not None:
        check_android(package)
        folded = package.casefold()
        if folded in blocklist("action_packages") or any(word in folded for word in blocklist("action_keywords")):
            raise ValueError("Phone actions are blocked in this Android app.")


def sensitive(*values):
    return any(
        re.search(rf"(?<!\w){re.escape(word)}(?!\w)", value.casefold())
        for word in blocklist("sensitive_words") for value in values
    )


def editable_field(root, package, snapshot=None):
    # Inside a task, typing must target the exact screen the task loop observed.
    expected = step_snapshot.get()
    if expected is not None and (
        snapshot is None
        or (snapshot.serial, snapshot.package, snapshot.digest)
        != (expected.serial, expected.package, expected.digest)
    ):
        raise ValueError("The screen changed after the task observed it.")
    focused = [node for node in root.iter("node") if node.get("focused") == "true"]
    if len(focused) != 1:
        raise ValueError("Focus a single ordinary text field yourself before typing.")
    node = focused[0]
    attrs = node.attrib
    if attrs.get("password") == "true" or any(
        PRIVATE_FIELD.search(attrs.get(key, "")) or phone_eyes.DIGITS.search(attrs.get(key, ""))
        for key in ("text", "content-desc", "resource-id", "hint")
    ):
        raise ValueError("Typing is blocked in password, OTP, PIN, or card fields.")
    if (
        attrs.get("package") != package or attrs.get("enabled") != "true"
        or not (attrs.get("class", "").endswith("EditText") or attrs.get("editable") == "true")
    ):
        raise ValueError("Focus a single ordinary text field yourself before typing.")
    return attrs.get("content-desc") or attrs.get("resource-id") or "text field"


def bound_to(phone, serial, package):
    def guard():
        permits_actions()
        current = phone.foreground(serial)
        permits_actions(current)
        if current != package:
            raise ValueError("The Android foreground app changed.")
    return guard


def observe():
    permits_actions()
    phone = Phone()
    serial = phone.device()
    package = phone.foreground(serial)
    permits_actions(package)
    guard = bound_to(phone, serial, package)
    return phone, phone_eyes.read_snapshot(phone, serial, package, guard)


@dataclass(frozen=True)
class Plan:
    phone: Phone
    snapshot: phone_eyes.Snapshot
    action: str
    args: tuple
    label: str
    sensitive: bool
    typed_length: int = 0
    expires: float | None = None


def select_element(snapshot, text=None, index=None, snapshot_id=None, previous=None):
    if index is not None:
        if (
            previous is None or previous.id != snapshot_id
            or time.monotonic() - previous.when > SNAPSHOT_TTL
            or previous.serial != snapshot.serial or previous.package != snapshot.package
            or previous.digest != snapshot.digest
        ):
            raise ValueError("Snapshot is stale or the app changed. Read the UI again.")
        if type(index) is not int or not 1 <= index <= min(phone_eyes.MAX_ELEMENTS, len(previous.elements)):
            raise ValueError("Use an index shown in the latest UI snapshot.")
        matches = [previous.elements[index - 1]]
    else:
        if not isinstance(text, str) or not text.strip() or len(text) > 120:
            raise ValueError("Provide an exact element label of 1–120 characters.")
        matches = [
            node for node in snapshot.elements
            if text.strip().casefold() in (node["text"].strip().casefold(), node["content-desc"].strip().casefold())
            and node["clickable"] and node["enabled"] and node["package"] == snapshot.package
        ]
        if len(matches) != 1:
            candidates = matches or [
                node for node in snapshot.elements
                if node["clickable"] and node["enabled"] and node["package"] == snapshot.package
            ]
            entries = [{"text": (node["text"] or node["content-desc"])[:120], "bounds": node["bounds"]}
                       for node in candidates[:10]]
            raise ValueError("No unique clickable match. Which element should Gwen use?\n"
                             + untrusted_data(json.dumps(entries, ensure_ascii=True)))
    selected = matches[0]
    if not selected["clickable"] or not selected["enabled"] or selected["package"] != snapshot.package:
        raise ValueError("Choose a clickable element belonging to the foreground app.")
    bounds = phone_eyes.BOUNDS.fullmatch(selected["bounds"])
    left, top, right, bottom = map(int, bounds.groups())
    x, y = (left + right) // 2, (top + bottom) // 2
    if not (0 <= x <= 16384 and 0 <= y <= 16384):
        raise ValueError("The element center is outside supported screen bounds.")
    return selected, ("tap", str(x), str(y))


def swipe_args(phone, serial, direction, amount):
    if direction not in ("up", "down", "left", "right") or amount not in ("small", "medium", "large"):
        raise ValueError("Choose up, down, left, or right and small, medium, or large.")
    output = phone.run(["shell", "wm", "size"], serial=serial).decode(errors="replace")
    sizes = re.findall(r"(?m)^(?:Physical|Override) size: (\d{1,5})x(\d{1,5})\s*$", output)
    if not sizes:
        raise ValueError("Could not verify the Android display size.")
    width, height = map(int, sizes[-1])
    if not (100 <= width <= 16384 and 100 <= height <= 16384):
        raise ValueError("Unsupported Android display size.")
    fraction, duration = {"small": (0.20, 250), "medium": (0.40, 350), "large": (0.65, 500)}[amount]
    dx = round(width * fraction / 2) if direction in ("left", "right") else 0
    dy = round(height * fraction / 2) if direction in ("up", "down") else 0
    if direction in ("left", "up"):
        dx, dy = -dx, -dy
    x, y = width // 2, height // 2
    return ("swipe", *map(str, (x - dx, y - dy, x + dx, y + dy, duration)))


def prepare(action, **arguments):
    previous = phone_eyes.latest_snapshot
    phone, snapshot = observe()
    focused = [
        node.get(key, "") for node in snapshot.root.iter("node")
        if node.get("focused") == "true" and node.get("clickable") == "true"
        and node.get("password") != "true"
        for key in ("text", "content-desc")
    ]
    label, typed_length, target = action, 0, None
    values = list(focused)
    if action in ("tap_text", "tap_index"):
        expected = {"text"} if action == "tap_text" else {"index", "snapshot_id"}
        if set(arguments) != expected or (action == "tap_index" and type(arguments["index"]) is not int):
            raise ValueError("Provide the exact arguments for this tap.")
        element, args = select_element(snapshot, previous=previous, **arguments)
        label = element["text"] or element["content-desc"] or "unlabelled element"
        values.extend((element["text"], element["content-desc"]))
        target = {key: element[key] for key in ("text", "content-desc", "bounds")}
    elif action == "type_text":
        text = arguments.get("text")
        if set(arguments) != {"text"} or not isinstance(text, str) or not TYPING.fullmatch(text):
            raise ValueError("Use 1–200 ASCII letters, digits, spaces, or basic punctuation.")
        if phone_eyes.DIGITS.search(text):
            raise ValueError("Typing long digit sequences is blocked.")
        label = editable_field(snapshot.root, snapshot.package, snapshot)
        values.extend((label, text))
        args = ("text", shlex.quote(text.replace(" ", "%s")))
        typed_length = len(text)
    elif action == "swipe":
        if set(arguments) != {"direction", "amount"}:
            raise ValueError("Specify direction and amount.")
        args = swipe_args(phone, snapshot.serial, **arguments)
        x, y = map(int, args[1:3])
        for node in snapshot.elements:
            left, top, right, bottom = map(int, phone_eyes.BOUNDS.fullmatch(node["bounds"]).groups())
            if node["package"] == snapshot.package and left <= x < right and top <= y < bottom:
                if sensitive(node["text"], node["content-desc"]):
                    target = {key: node[key] for key in ("text", "content-desc", "bounds")}
                    values.extend((node["text"], node["content-desc"]))
                    break
    else:
        if arguments or action not in ("home", "back"):
            raise ValueError("Unsupported phone action.")
        args = ("keyevent", "KEYCODE_HOME" if action == "home" else "KEYCODE_BACK")
    needs_approval = sensitive(*values)
    preview = f"App: {snapshot.package}. Target: {json.dumps(label, ensure_ascii=True)}."
    if needs_approval:
        preview += " This sensitive action requires individual approval."
        if target:
            preview += " Exact element: " + json.dumps(target, ensure_ascii=True) + "."
        if focused:
            preview += " Focused button: " + json.dumps(focused, ensure_ascii=True) + "."
    return {"plan": Plan(phone, snapshot, action, args, label, needs_approval, typed_length,
                         previous.when + SNAPSHOT_TTL if action == "tap_index" else None)}, preview


def perform(plan):
    before = plan.snapshot
    guard = bound_to(plan.phone, before.serial, before.package)
    current = phone_eyes.read_snapshot(plan.phone, before.serial, before.package, guard, publish=False)
    if current.digest != before.digest or (plan.expires is not None and time.monotonic() > plan.expires):
        raise ValueError("The screen or snapshot changed before execution. Read the UI again.")
    guard()
    permits_actions(before.package)
    plan.phone.run(["shell", "input", *plan.args], serial=before.serial)
    applied = step_applied.get()
    if applied is not None:
        applied.set()
    time.sleep(0.4)
    _, after = observe()
    if task_guard.get() is not None:
        return "Phone action completed and the new UI was read."
    return f"Phone action completed. Current UI:\n{after.display()}"
