import os
from pathlib import Path
from threading import Event

local_panic = Event()


def panic_path():
    return Path.home() / ".gwen" / "phone-panic"


def is_panicked():
    if local_panic.is_set():
        return True
    try:
        panic_path().lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def check_enabled():
    if is_panicked():
        raise ValueError("Phone actions are disabled. Use /resume to re-enable them.")


def panic():
    local_panic.set()
    path = panic_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return
    os.close(fd)


def resume():
    panic_path().unlink(missing_ok=True)
    local_panic.clear()
