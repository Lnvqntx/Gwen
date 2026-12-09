import hashlib
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import uuid4
import re
import shlex
import xml.etree.ElementTree as ET

from . import vision
from .phone import PNG, Phone, screen_source
from .tool_data import untrusted_data
from .workspace import MAX_TRANSFER_BYTES

vision_scope = ContextVar("vision_scope", default=None)

MAX_XML_BYTES = 512 * 1024
MAX_ELEMENTS = 40
MAX_FIELD_CHARS = 120
DIGITS = re.compile(r"\d(?:[\s./\-\u00a0]*\d){3,}")
BOUNDS = re.compile(r"\[(-?\d{1,7}),(-?\d{1,7})\]\[(-?\d{1,7}),(-?\d{1,7})\]")
DUMP_SCRIPT = (
    'dump=$(mktemp /data/local/tmp/gwen-ui.XXXXXXXX) || exit 1; '
    'trap \'rm -f -- "$dump"\' EXIT; '
    'uiautomator dump "$dump" >/dev/null && '
    f'head -c {MAX_XML_BYTES + 1} "$dump"'
)


def phone_foreground_app():
    phone = Phone()
    return untrusted_data(phone.foreground(phone.device()))


def phone_describe_screen(keep=False):
    vision.verify_keep(keep)
    phone, serial, foreground_guard = screen_source()
    scope = vision_scope.get()
    if scope and (serial, foreground_guard.package) != scope[:2]:
        raise ValueError("The Android foreground app changed before task vision.")

    def guard():
        if scope:
            scope[2](foreground_guard.package)
        foreground_guard()

    settings = vision.vision_settings()

    def capture(path):
        if scope:
            current = read_snapshot(phone, serial, foreground_guard.package, guard, publish=False)
            if next(current.root.iter("node"), None) is not None:
                raise ValueError("Task vision is only allowed when the UI tree is empty.")
            guard()
        data = phone.run(["exec-out", "screencap", "-p"], serial=serial)
        if len(data) > MAX_TRANSFER_BYTES or not data.startswith(PNG):
            raise ValueError("Android returned an invalid or oversized screenshot.")
        path.write_bytes(data)

    return vision.describe_capture("phone", keep, capture, guard, settings)


def visible_nodes(root):
    # Do not visit descendants of hidden nodes or password fields.
    stack = [iter(root)]
    while stack:
        node = next(stack[-1], None)
        if node is None:
            stack.pop()
            continue
        if (
            node.get("password", "").casefold() == "true"
            or node.get("visible-to-user", "").casefold() == "false"
            or node.get("displayed", "").casefold() == "false"
        ):
            continue
        if node.tag == "node":
            yield node
        stack.append(iter(node))


def ui_tree(data):
    if len(data) > MAX_XML_BYTES:
        raise ValueError("The Android UI dump exceeds the size limit.")
    try:
        xml = data.decode("utf-8-sig")
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.IGNORECASE):
            raise ValueError
        root = ET.fromstring(xml)
        if root.tag != "hierarchy":
            raise ValueError
    except (UnicodeError, ET.ParseError, ValueError):
        raise ValueError("Android returned an invalid UI dump.") from None

    return root


def ui_elements(root):
    elements = []
    for node in visible_nodes(root):
        attrs = node.attrib
        text = attrs.get("text", "")
        desc = attrs.get("content-desc", "")
        resource = attrs.get("resource-id", "")
        clickable = attrs.get("clickable", "").casefold() == "true"
        if DIGITS.search(text) or DIGITS.search(desc) or not (text or desc or resource or clickable):
            continue
        bounds = attrs.get("bounds", "")
        match = BOUNDS.fullmatch(bounds)
        if not match:
            continue
        left, top, right, bottom = map(int, match.groups())
        if right <= left or bottom <= top or right <= 0 or bottom <= 0:
            continue
        elements.append({
            "text": text, "content-desc": desc, "resource-id": resource,
            "clickable": clickable, "bounds": bounds, "package": attrs.get("package", ""),
            "enabled": attrs.get("enabled", "true") == "true",
        })
    return elements


def format_ui(elements, snapshot_id=None):
    lines = [f"Snapshot: {snapshot_id}"] if snapshot_id else []
    if not elements:
        lines.append("No visible elements after redaction.")
    for index, element in enumerate(elements[:MAX_ELEMENTS], 1):
        row = {key: value[:MAX_FIELD_CHARS] if isinstance(value, str) else value
               for key, value in element.items() if key not in {"package", "enabled"}}
        if snapshot_id:
            row["index"] = index
        lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    if len(elements) > MAX_ELEMENTS:
        lines.append("[More elements omitted]")
    return untrusted_data("\n".join(lines))


def parse_ui(data):
    return format_ui(ui_elements(ui_tree(data)))


@dataclass(frozen=True)
class Snapshot:
    id: str
    when: float
    serial: str
    package: str
    digest: str
    root: ET.Element
    elements: list

    def display(self):
        return format_ui(self.elements, self.id)


latest_snapshot = None


def read_snapshot(phone, serial, package, guard, *, publish=True):
    global latest_snapshot
    guard()
    data = phone.run(["shell", "-T", "sh", "-c", shlex.quote(DUMP_SCRIPT)],
                     serial=serial, timeout=30)
    guard()
    root = ui_tree(data)
    snapshot = Snapshot(uuid4().hex, time.monotonic(), serial, package,
                        hashlib.sha256(data).hexdigest(), root, ui_elements(root))
    if publish:
        latest_snapshot = snapshot
    return snapshot


def phone_read_ui(source=None, quiet=False):
    # source comes from hands.prepare_read_ui; quiet only decided whether a prompt was shown.
    phone, serial, guard = source or screen_source()
    return read_snapshot(phone, serial, guard.package, guard).display()
