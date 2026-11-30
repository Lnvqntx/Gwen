import json

from . import vision
from .mac import mac_command
from .screen_privacy import check_mac
from .tool_data import untrusted_data

FRONTMOST_SCRIPT = """ObjC.import('AppKit');
var app = $.NSWorkspace.sharedWorkspace.frontmostApplication;
JSON.stringify([ObjC.unwrap(app.localizedName), ObjC.unwrap(app.bundleIdentifier),
                Number(app.processIdentifier)]);
"""


def frontmost():
    try:
        output = mac_command(["/usr/bin/osascript", "-l", "JavaScript", "-e", FRONTMOST_SCRIPT])
        name, bundle_id, pid = json.loads(output)
        if not isinstance(name, str) or not name.strip() or not isinstance(bundle_id, str) or not bundle_id.strip():
            raise ValueError
        if type(pid) is not int or pid <= 0:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Could not verify the foreground Mac app.") from None
    return name, bundle_id, pid


def mac_frontmost_app():
    name, _, _ = frontmost()
    return untrusted_data(name[:160])


def mac_describe_screen(keep=False):
    vision.verify_keep(keep)
    initial = frontmost()
    check_mac(*initial[:2])
    settings = vision.vision_settings()

    def guard():
        current = frontmost()
        check_mac(*current[:2])
        if current != initial:
            raise ValueError("The Mac foreground app changed. Request a new capture.")

    def capture(path):
        mac_command(["/usr/sbin/screencapture", "-x", "-m", "-t", "png", str(path)], timeout=20)

    return vision.describe_capture("mac", keep, capture, guard, settings)
