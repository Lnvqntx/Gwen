import os
import stat
from datetime import datetime
from pathlib import Path

from .registry import Tier, ToolRegistry

MAX_FILE_BYTES = 16 * 1024
registry = ToolRegistry()


@registry.register(
    name="get_time",
    description="Get the current local date, time, and UTC offset.",
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    tier=Tier.AUTO,
)
def get_time():
    return datetime.now().astimezone().isoformat(timespec="seconds")


@registry.register(
    name="read_text_file",
    description=(
        "Read a UTF-8 text file under the user's home directory, up to 16 KiB. "
        "Relative paths start at the home directory."
    ),
    input_schema={
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    },
    tier=Tier.AUTO,
)
def read_text_file(path):
    if not isinstance(path, str) or not path:
        raise ValueError("Provide a non-empty path string.")

    try:
        home = Path.home().resolve(strict=True)
        target = (home / Path(path).expanduser()).resolve(strict=True)
        parts = target.relative_to(home).parts
    except (ValueError, OSError, RuntimeError):
        raise ValueError("Provide an existing path inside the home directory.") from None

    if not parts or ".env" in (Path(path).name.casefold(), parts[-1].casefold()):
        raise ValueError("This path is unavailable to the file reader.")

    # Walk from an open home directory without following replacement symlinks.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory = os.open(home, directory_flags)
        try:
            for part in parts[:-1]:
                child = os.open(part, directory_flags, dir_fd=directory)
                os.close(directory)
                directory = child

            # Nonblocking open keeps a replaced file or a FIFO from hanging chat.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(parts[-1], flags, dir_fd=directory), "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("Only regular files can be read.")
                try:
                    config_info = os.stat(".env")
                except FileNotFoundError:
                    pass
                else:
                    if os.path.samestat(info, config_info):
                        raise ValueError("This path is unavailable to the file reader.")
                if info.st_size > MAX_FILE_BYTES:
                    raise ValueError("The file exceeds 16 KiB.")
                data = file.read(MAX_FILE_BYTES + 1)
        finally:
            os.close(directory)
    except OSError:
        raise ValueError("The file could not be opened or read.") from None

    if len(data) > MAX_FILE_BYTES:
        raise ValueError("The file exceeds 16 KiB.")
    if b"\0" in data:
        raise ValueError("The file contains binary data.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("The file must contain UTF-8 text.") from None
