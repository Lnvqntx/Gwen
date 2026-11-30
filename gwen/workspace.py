import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from .files import open_directory, save_note

MAX_TRANSFER_BYTES = 10 * 1024 * 1024


def workspace_parts(filename):
    if not isinstance(filename, str) or len(filename) > 240:
        raise ValueError("Use a relative file path inside GwenWorkspace.")
    parts = filename.split("/")
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,119}", part) for part in parts):
        raise ValueError("Use visible file and folder names inside GwenWorkspace.")
    return parts


@contextmanager
def workspace_directory(parts=(), *, create=False):
    home = Path.home().resolve(strict=True)
    with open_directory(home) as directory:
        if create:
            try:
                os.mkdir("GwenWorkspace", 0o700, dir_fd=directory)
            except FileExistsError:
                pass
        with open_directory("GwenWorkspace", dir_fd=directory) as root:
            if create and parts:
                # Only callers with fixed child directory names request creation.
                if len(parts) != 1:
                    raise ValueError("Cannot create nested transfer directories.")
                try:
                    os.mkdir(parts[0], 0o700, dir_fd=root)
                except FileExistsError:
                    pass
            if parts:
                with open_directory(".", parts, dir_fd=root) as child:
                    yield child
            else:
                yield root


def read_workspace(filename, limit=MAX_TRANSFER_BYTES):
    *folders, name = workspace_parts(filename)
    try:
        with workspace_directory(folders) as parent:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Choose a regular workspace file without hard links.")
                if info.st_size > limit:
                    raise ValueError("The workspace file exceeds the transfer size limit.")
                data = file.read(limit + 1)
    except OSError:
        raise ValueError("The workspace file could not be opened safely.") from None
    if len(data) > limit:
        raise ValueError("The workspace file exceeds the transfer size limit.")
    return data


def save_workspace(filename, data, *, folder=(), limit=MAX_TRANSFER_BYTES):
    if len(workspace_parts(filename)) != 1:
        raise ValueError("Choose a single filename.")
    if len(data) > limit:
        raise ValueError("The file exceeds the transfer size limit.")
    try:
        with workspace_directory(folder, create=True) as parent:
            save_note(parent, filename, data, overwrite=False)
    except FileExistsError:
        raise
    except OSError:
        raise ValueError("The file could not be saved safely inside GwenWorkspace.") from None
