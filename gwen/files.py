import os
import re
import stat
from contextlib import contextmanager
from itertools import islice
from pathlib import Path
from uuid import uuid4

from .tool_data import untrusted_data

DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_DIRECTORY_ENTRIES = 50
MAX_NOTE_BYTES = 16 * 1024


def home_path(path):
    if not isinstance(path, str) or not path:
        raise ValueError("Provide a non-empty path string.")
    try:
        home = Path.home().resolve(strict=True)
        target = (home / Path(path).expanduser()).resolve(strict=True)
        return home, target.relative_to(home).parts
    except (ValueError, OSError, RuntimeError):
        raise ValueError("Provide an existing path inside the home directory.") from None


@contextmanager
def open_directory(root, parts=(), *, dir_fd=None):
    # Open each component relative to a descriptor and reject replacement symlinks.
    directory = os.open(root, DIRECTORY_FLAGS, dir_fd=dir_fd)
    try:
        for part in parts:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


def list_directory(path="."):
    home, parts = home_path(path)
    if any(part.startswith(".") for part in parts):
        raise ValueError("Provide a non-hidden directory inside your home folder.")
    try:
        with open_directory(home, parts) as directory, os.scandir(directory) as entries:
            visible = (entry.name for entry in entries if not entry.name.startswith("."))
            names = list(islice(visible, MAX_DIRECTORY_ENTRIES + 1))
    except OSError:
        raise ValueError("The directory could not be opened.") from None
    lines = [repr(name) for name in sorted(names[:MAX_DIRECTORY_ENTRIES])]
    if len(names) > MAX_DIRECTORY_ENTRIES:
        lines.append("[More entries omitted]")
    return untrusted_data("\n".join(lines) if lines else "[No visible entries]")


def write_note(filename, text, overwrite=False):
    if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,79}\.txt", filename):
        raise ValueError("Provide a simple .txt filename with no directory components.")
    if not isinstance(text, str) or not isinstance(overwrite, bool):
        raise ValueError("Provide text and a boolean overwrite value.")
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Note text must be valid UTF-8.") from None
    if len(data) > MAX_NOTE_BYTES:
        raise ValueError("The note exceeds 16 KiB.")

    try:
        home = Path.home().resolve(strict=True)
        with open_directory(home) as directory:
            try:
                os.mkdir("GwenWorkspace", mode=0o700, dir_fd=directory)
            except FileExistsError:
                pass
            with open_directory("GwenWorkspace", dir_fd=directory) as workspace:
                save_note(workspace, filename, data, overwrite)
    except FileExistsError:
        raise ValueError("That note exists. To replace it, request overwrite and approve the overwrite prompt.") from None
    except OSError:
        raise ValueError("The note could not be written inside GwenWorkspace.") from None
    return "Saved the note in GwenWorkspace."


def save_note(directory, filename, data, overwrite):
    if overwrite:
        try:
            current = os.stat(filename, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(current.st_mode):
                raise ValueError("Only regular notes can be overwritten.")

    temporary = f".gwen-{uuid4().hex}"
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode=0o600, dir_fd=directory,
    )
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
        if overwrite:
            os.replace(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
        else:
            os.link(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass
