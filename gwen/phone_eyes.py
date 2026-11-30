import json
import re
import shlex
import xml.etree.ElementTree as ET

from . import vision
from .phone import PNG, Phone, screen_source
from .tool_data import untrusted_data
from .workspace import MAX_TRANSFER_BYTES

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
    phone, serial, guard = screen_source()
    settings = vision.vision_settings()

    def capture(path):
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


def parse_ui(data):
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

    lines = []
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
        if len(lines) == MAX_ELEMENTS:
            lines.append("[More elements omitted]")
            break
        lines.append(json.dumps({
            "text": text[:MAX_FIELD_CHARS],
            "content-desc": desc[:MAX_FIELD_CHARS],
            "resource-id": resource[:MAX_FIELD_CHARS],
            "clickable": clickable,
            "bounds": bounds,
        }, ensure_ascii=False, separators=(",", ":")))
    return untrusted_data("\n".join(lines) or "No visible elements after redaction.")


def phone_read_ui():
    phone, serial, guard = screen_source()
    data = phone.run(["shell", "-T", "sh", "-c", shlex.quote(DUMP_SCRIPT)],
                     serial=serial, timeout=30)
    guard()
    return parse_ui(data)
