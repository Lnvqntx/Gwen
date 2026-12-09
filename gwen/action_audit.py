import fcntl
import hashlib
import hmac
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from . import owner_turn
from .phone_eyes import DIGITS
from .task_sessions import task_id

MAX_LOG_BYTES = 256 * 1024
label_key = os.urandom(32)


def audit_path():
    return Path.home() / ".gwen" / "actions.log"


def append(record):
    path = audit_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    lock_flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    lock_fd = os.open(path.with_suffix(".lock"), lock_flags, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        data = (json.dumps(record, ensure_ascii=True) + "\n").encode("utf-8")
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = 0
        if size + len(data) > MAX_LOG_BYTES:
            path.replace(path.with_suffix(".log.1"))
        fd = os.open(path, lock_flags | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as log:
            log.write(data)
    finally:
        os.close(lock_fd)


def step_label(plan):
    """The target label of one task step for the owner's audit log. Never typed text or long digits."""
    if plan is None:
        return None
    if plan.action not in {"tap_text", "tap_index", "type_text"}:
        return plan.action
    label = " ".join(plan.label.split())
    typed = [text for _, text in (owner_turn.current().typed if owner_turn.current() else ())]
    if plan.typed:
        typed.append(plan.typed)
    folded = owner_turn.normalise(label)
    # A field or button whose label shows something Gwen typed would leak it: keep only a marker.
    if any(text.strip() and re.search(rf"(?<!\w){re.escape(owner_turn.normalise(text))}(?!\w)", folded)
           for text in typed):
        return "[typed text]"
    return DIGITS.sub("[digits]", label)[:60]


def record_action(name, arguments, prepared, outcome):
    plan = (prepared or {}).get("plan")
    label = None
    if plan and plan.action in {"tap_text", "tap_index", "type_text"}:
        # Labels can be private screen text. Correlate them within the process without logging them.
        label = hmac.new(label_key, plan.label.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    text = arguments.get("text")
    length = len(text) if name == "phone_type_text" and isinstance(text, str) else None
    if plan and plan.sent_text and plan.action != "type_text":
        # An owner-worded send: the length of the message, never the message.
        length = len(plan.sent_text)
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "task_id": task_id.get(),
        "action": name,
        "target_label_ref": label,
        "app_package": plan.snapshot.package if plan else None,
        "approval": plan.approval if plan else None,
        "outcome": outcome,
        "typed_length": length,
    }
    if record["task_id"] is not None:
        # Each task step names its target so the owner can follow the task. Typed text is never logged.
        record["target_label"] = step_label(plan)
    append(record)


def record_open(name, arguments, prepared, outcome):
    app = (prepared or {}).get("app")
    append({
        "timestamp": datetime.now(UTC).isoformat(),
        "task_id": task_id.get(),
        "action": name,
        "app": getattr(app, "target", None),
        "approval": ("auto" if app.auto else "ask") if app is not None else None,
        "outcome": outcome,
    })
