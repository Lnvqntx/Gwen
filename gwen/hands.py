import json
import re
import shlex
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from . import app_policy, owner_turn, phone_eyes
from . import phone as android
from .phone import Phone
from .phone_safety import check_enabled
from .screen_privacy import blocklist, check_android
from .tool_data import untrusted_data, web_url

task_guard = ContextVar("task_guard", default=None)
step_snapshot = ContextVar("step_snapshot", default=None)
step_applied = ContextVar("step_applied", default=None)
TYPING = re.compile(r"[A-Za-z0-9 .,_!?\-:@+'/()]{1,200}")
PRIVATE_FIELD = re.compile(r"otp|pin|cvv|cvc|card|password|passcode|verification.?code", re.I)
SNAPSHOT_TTL = 30
# These words always ask, in quiet mode or not, whatever sensitive_apps.json says.
ALWAYS_ASK = (
    "pay", "purchase", "buy", "order", "checkout", "transfer", "delete", "remove", "erase", "reset",
    "install", "uninstall", "grant", "allow", "sign out", "log out", "call", "dial", "submit", "confirm",
    "post", "publish", "tweet", "share",
)
# These may run without a prompt only when the owner worded both the text and the recipient.
OWNER_WORDED = frozenset({"send", "reply", "comment"})
# Words that never name a recipient.
STOPWORDS = frozenset("""
the and for you your him her his hers them they their this that these those with from into onto about
text message messages msg tell say saying said ask please can could would will just now then also
chat dm reply send sent comment write type typing post app open phone back there here what when where
who whom how why yes not but all any one some get got let lets make sure okay hey hello thanks thank
saying know see via latest last first new old next whatsapp
""".split())
CHAT_TITLE = re.compile(
    r"(?:^|[:/_])(?:conversation_contact_name|contact_name|chat_title|toolbar_title|action_bar_title|title)$", re.I,
)
# serial -> default home launcher package, detected once per process.
launchers = {}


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


def matched_words(words, values):
    return {
        word for word in words for value in values
        if isinstance(value, str) and re.search(rf"(?<!\w){re.escape(word)}(?!\w)", value.casefold())
    }


def sensitive_words(*values):
    """Every sensitive or always-ask word present in values."""
    return matched_words((*blocklist("sensitive_words"), *ALWAYS_ASK), values)


def sensitive(*values):
    return bool(sensitive_words(*values))


def gated_package(package):
    """True for packages that match the sensitive or action-blocked lists."""
    folded = package.casefold()
    return (
        folded in blocklist("android_packages") or any(word in folded for word in blocklist("android_keywords"))
        or folded in blocklist("action_packages") or any(word in folded for word in blocklist("action_keywords"))
    )


def app_mode(package, policy=None):
    """"auto" or "ask" for taps, swipes and typing in this app. Unlisted apps follow unlisted_apps."""
    policy = policy or app_policy.load()
    entry = policy.phone_entry(package)
    if entry is not None:
        return "auto" if entry.auto else "ask"
    if gated_package(package):
        return "ask"
    return policy.unlisted_apps


def home_launcher(phone_, serial):
    if serial not in launchers:
        try:
            package = android.home_launcher(phone_, serial)
        except ValueError:
            return None
        if package is None:
            return None
        launchers[serial] = package
    return launchers[serial]


def quiet_mode():
    try:
        return app_policy.load().quiet_mode
    except (OSError, ValueError):
        return False


def foreground_quiet():
    """(quiet, package): quiet when quiet mode is on and no sensitive or blocked app is in front."""
    if not quiet_mode():
        return False, None
    try:
        check_enabled()
        phone_ = Phone()
        package = phone_.foreground(phone_.device())
        check_android(package)
    except ValueError:
        return False, None
    return not gated_package(package), package


def read_ui_quiet(package, policy=None):
    """In quiet mode, reading the UI runs without a prompt for policy-auto apps and for
    unlisted apps that match no sensitive or blocked list. Listed ask apps still ask."""
    policy = policy or app_policy.load()
    if not policy.quiet_mode:
        return False
    entry = policy.phone_entry(package)
    if entry is not None:
        return entry.auto and not entry.sensitive
    return not gated_package(package)


def prepare_read_ui():
    # screen_source refuses sensitive apps exactly as before; redaction happens when the UI is read.
    source = android.screen_source()
    package = source[2].package
    try:
        quiet = read_ui_quiet(package)
    except (OSError, ValueError):
        quiet = False
    return {"source": source, "quiet": quiet}, f"Foreground app: {package}."


def foreground():
    check_enabled()
    phone_ = Phone()
    return phone_.foreground(phone_.device())


def wait_foreground(packages, attempts=6):
    """Wait briefly for one of packages to reach the foreground after a launch."""
    for _ in range(attempts):
        if foreground() in packages:
            return True
        time.sleep(0.5)
    return foreground() in packages


def prepare_media(action):
    action = android.media_action(action)
    quiet, package = foreground_quiet()
    return {"action": action, "quiet": quiet}, f"Media key: {action}." + (f" Foreground app: {package}." if package else "")


def media(action, quiet):
    return android.phone_media(action)


def prepare_url(url):
    url = web_url(url)
    quiet, package = foreground_quiet()
    # A URL naming an always-ask word (checkout, pay...) still asks.
    quiet = quiet and not sensitive(url)
    return {"url": url, "quiet": quiet}, f"Foreground app: {package}." if package else ""


def open_url(url, quiet):
    return android.phone_open_url(url)


def quiet_call(prepared):
    return prepared.get("quiet") is True


def quiet_plan(prepared):
    plan = prepared.get("plan")
    return isinstance(plan, Plan) and plan.approval in ("quiet", "owner_worded")


def missing_apps():
    """Launchable phone apps not in the owner's policy (read-only)."""
    policy = app_policy.load()
    listed = {entry.target.casefold() for entry in policy.phone}
    missing = [package for package in android.launchable_packages() if package.casefold() not in listed]
    if not missing:
        return "Every launchable phone app is already in your app policy."
    lines = ["Launchable phone apps not in your app policy:"]
    for package in missing[:200]:
        mode = "stays gated (sensitive or blocked)" if gated_package(package) else f"unlisted: {policy.unlisted_apps}"
        lines.append(f"- {package} ({mode})")
    if len(missing) > 200:
        lines.append("[More apps omitted]")
    lines.append('Add any of them to ~/.gwen/app_policy.json by hand with a friendly "name".')
    return "\n".join(lines)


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
    # "quiet" or "owner_worded" runs without a prompt; "ask" keeps the single-step approval.
    approval: str = "ask"
    # Kept in memory for this call only; never logged or audited.
    typed: str = field(default="", repr=False)
    recipient: str | None = field(default=None, repr=False)
    sent_text: str | None = field(default=None, repr=False)


def label_words(text):
    return set(re.findall(r"[^\W\d_]{3,}", owner_turn.normalise(text)))


def name_tokens(turn, text, package):
    """Words of 3+ letters in the owner's message that could name a recipient."""
    excluded = set(STOPWORDS) | label_words(text)
    for word in (*blocklist("sensitive_words"), *ALWAYS_ASK):
        excluded |= label_words(word)
    entry = app_policy.load().phone_entry(package)
    excluded |= label_words(package.replace(".", " "))
    if entry is not None:
        for key in (entry.name, *entry.aliases):
            excluded |= label_words(key)
    return label_words(turn.message) - excluded


def chat_titles(snapshot):
    return [
        node.get("text", "") for node in phone_eyes.visible_nodes(snapshot.root)
        if node.get("package") == snapshot.package and node.get("text", "").strip()
        and CHAT_TITLE.search(node.get("resource-id", ""))
    ]


def composed_text(snapshot):
    """Text typed this turn in this app that still sits in an editable field on screen, or None."""
    turn = owner_turn.current()
    typed = [text for package, text in (turn.typed if turn else ()) if package == snapshot.package]
    if not typed:
        return None
    wanted = owner_turn.normalise(typed[-1])
    for node in phone_eyes.visible_nodes(snapshot.root):
        attrs = node.attrib
        if (
            attrs.get("package") == snapshot.package
            and (attrs.get("class", "").endswith("EditText") or attrs.get("editable") == "true")
            and owner_turn.normalise(attrs.get("text", "")) == wanted
        ):
            return typed[-1]
    return None


def owner_recipient(snapshot, text):
    """The recipient label when the owner's latest message worded both text and recipient, else None."""
    turn = owner_turn.current()
    if turn is None or not text or not turn.contains(text):
        return None
    tokens = name_tokens(turn, text, snapshot.package)
    if not tokens:
        return None
    labels = [label for package, label in turn.tapped if package == snapshot.package]
    for label in (*labels, *chat_titles(snapshot)):
        if tokens & label_words(label):
            return " ".join(label.split())[:60]
    return None


def check_unique_recipient(snapshot, label):
    """Raise when the owner's named person matches more than one result on screen: ask, never guess."""
    turn = owner_turn.current()
    if turn is None:
        return
    tokens = name_tokens(turn, "", snapshot.package) & label_words(label)
    if not tokens:
        return
    matches = {
        " ".join((node["text"] or node["content-desc"]).split())
        for node in snapshot.elements
        if node["clickable"] and node["enabled"] and node["package"] == snapshot.package
        and tokens & label_words(node["text"] or node["content-desc"])
    }
    if len({owner_turn.normalise(match) for match in matches}) > 1:
        # Name the person in the owner's own spelling (the owner's words, not screen text).
        words = [re.search(rf"(?<!\w){re.escape(token)}(?!\w)", turn.message, re.I) for token in sorted(tokens)]
        name = " ".join(word.group() if word else token for word, token in zip(words, sorted(tokens)))
        raise ValueError(
            f"More than one result matches \"{name}\". Which one did you mean?\n"
            + untrusted_data(json.dumps(sorted(matches)[:10], ensure_ascii=True))
        )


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
        check_unique_recipient(snapshot, label)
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
    words = sensitive_words(*values)
    needs_approval = bool(words)
    approval, typed, recipient, sent_text = "ask", "", None, None
    if action == "type_text":
        typed = arguments["text"]
    if quiet_mode():
        if action in ("home", "back"):
            approval = "ask" if words else "quiet"
        elif snapshot.package == home_launcher(phone, snapshot.serial):
            # On the home screen, taps and swipes only; typing always asks.
            approval = "ask" if words or action == "type_text" else "quiet"
        elif app_mode(snapshot.package) == "auto":
            if not words:
                approval = "quiet"
            elif words <= OWNER_WORDED and action != "swipe":
                # send/reply/comment: only the owner's own words to the owner's named recipient.
                sent_text = typed if action == "type_text" else composed_text(snapshot)
                recipient = owner_recipient(snapshot, sent_text)
                if recipient is not None:
                    approval = "owner_worded"
                else:
                    sent_text = None
    preview = f"App: {snapshot.package}. Target: {json.dumps(label, ensure_ascii=True)}."
    if needs_approval:
        preview += " This sensitive action requires individual approval."
        if target:
            preview += " Exact element: " + json.dumps(target, ensure_ascii=True) + "."
        if focused:
            preview += " Focused button: " + json.dumps(focused, ensure_ascii=True) + "."
    return {"plan": Plan(phone, snapshot, action, args, label, needs_approval, typed_length,
                         previous.when + SNAPSHOT_TTL if action == "tap_index" else None, approval,
                         typed, recipient, sent_text)}, preview


def perform(plan):
    before = plan.snapshot
    guard = bound_to(plan.phone, before.serial, before.package)
    current = phone_eyes.read_snapshot(plan.phone, before.serial, before.package, guard, publish=False)
    if current.digest != before.digest or (plan.expires is not None and time.monotonic() > plan.expires):
        raise ValueError("The screen or snapshot changed before execution. Read the UI again.")
    guard()
    permits_actions(before.package)
    plan.phone.run(["shell", "input", *plan.args], serial=before.serial)
    turn = owner_turn.current()
    if turn is not None:
        if plan.action in ("tap_text", "tap_index"):
            turn.tapped.append((before.package, plan.label))
            if plan.approval == "owner_worded":
                turn.sent.append((plan.recipient, plan.sent_text))
        elif plan.action == "type_text":
            turn.typed.append((before.package, plan.typed))
    applied = step_applied.get()
    if applied is not None:
        applied.set()
    time.sleep(0.4)
    _, after = observe()
    if task_guard.get() is not None:
        return "Phone action completed and the new UI was read."
    return f"Phone action completed. Current UI:\n{after.display()}"
