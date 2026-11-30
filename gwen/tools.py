import os
import stat
from datetime import datetime
from pathlib import Path

from . import files, mac, reminders, search, storage
from .registry import Tier, ToolRegistry
from .tool_data import untrusted_data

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
    home, parts = files.home_path(path)
    if not parts or ".env" in (Path(path).name.casefold(), parts[-1].casefold()):
        raise ValueError("This path is unavailable to the file reader.")

    try:
        with files.open_directory(home, parts[:-1]) as directory:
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
    except OSError:
        raise ValueError("The file could not be opened or read.") from None

    if len(data) > MAX_FILE_BYTES:
        raise ValueError("The file exceeds 16 KiB.")
    if b"\0" in data:
        raise ValueError("The file contains binary data.")
    try:
        return untrusted_data(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise ValueError("The file must contain UTF-8 text.") from None


def object_schema(*, required=(), **types):
    schema = {
        "type": "object",
        "properties": {name: {"type": kind} for name, kind in types.items()},
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


registry.register(
    name="get_system_info", description="Get Mac battery level and charging state, free disk space, macOS version, and time.",
    input_schema=object_schema(), tier=Tier.AUTO,
)(mac.get_system_info)

registry.register(
    name="list_directory", description="List up to 50 visible names in a home directory. Path defaults to your home.",
    input_schema=object_schema(path="string"), tier=Tier.AUTO,
)(files.list_directory)

registry.register(
    name="web_search", description="Find a public reference using Wikipedia first and DuckDuckGo only as a fallback.",
    input_schema=object_schema(required=("query",), query="string"), tier=Tier.AUTO,
)(search.web_search)

registry.register(
    name="get_weather", description="Get current conditions and a three-day forecast for a city.",
    input_schema=object_schema(required=("location",), location="string"), tier=Tier.AUTO,
)(search.get_weather)

registry.register(
    name="wikipedia_search", description="Find a matching English Wikipedia article and summarize it.",
    input_schema=object_schema(required=("query",), query="string"), tier=Tier.AUTO,
)(search.wikipedia_search)

registry.register(
    name="list_voices", description="List installed macOS speech voices.",
    input_schema=object_schema(), tier=Tier.AUTO,
)(mac.list_voices)

registry.register(
    name="speak", description="Speak up to 500 characters aloud on the Mac.",
    input_schema=object_schema(required=("text",), text="string"), tier=Tier.AUTO,
)(mac.speak)

registry.register(
    name="open_app", description="Open an application by name with user confirmation.",
    input_schema=object_schema(required=("name",), name="string"), tier=Tier.CONFIRM,
)(mac.open_app)

registry.register(
    name="open_url", description="Open an HTTP or HTTPS URL in the configured browser with user confirmation.",
    input_schema=object_schema(required=("url",), url="string"), tier=Tier.CONFIRM,
)(mac.open_url)

registry.register(
    name="get_clipboard", description="Read up to 4,000 characters from the clipboard with user confirmation.",
    input_schema=object_schema(), tier=Tier.CONFIRM,
)(mac.get_clipboard)

registry.register(
    name="write_note",
    description=(
        "Write a .txt note in ~/GwenWorkspace with user confirmation. "
        "The note can be up to 16 KiB. Overwrite defaults to false. Set it true only if the user explicitly asks to replace the note."
    ),
    input_schema=object_schema(required=("filename", "text"), filename="string", text="string", overwrite="boolean"),
    tier=Tier.CONFIRM,
    confirmation_note="With overwrite=true, this can overwrite an existing note.",
)(files.write_note)

registry.register(
    name="notify", description="Show a local Mac notification with user confirmation.",
    input_schema=object_schema(required=("title", "message"), title="string", message="string"),
    tier=Tier.CONFIRM,
)(mac.notify)


registry.register(
    name="remember_fact",
    description="Save a fact for future conversations after showing its exact text for confirmation.",
    input_schema=object_schema(required=("text",), text="string"), tier=Tier.CONFIRM,
)(storage.remember_fact)

registry.register(
    name="list_memories", description="List stored facts and their numeric IDs.",
    input_schema=object_schema(), tier=Tier.AUTO,
)(storage.list_memories)

registry.register(
    name="forget_memory", description="Forget a stored fact by numeric ID after confirmation.",
    input_schema=object_schema(required=("memory_id",), memory_id="integer"), tier=Tier.CONFIRM,
)(storage.forget_memory)

registry.register(
    name="set_reminder",
    description=(
        "Schedule an owner Discord reminder after confirmation. Use an ISO date and time, "
        "a relative time like 'in 20 minutes', or a local time like 'tomorrow at 8 am'."
    ),
    input_schema=object_schema(required=("text", "when"), text="string", when="string"),
    tier=Tier.CONFIRM, prepare=reminders.prepare_reminder,
)(reminders.set_reminder)

registry.register(
    name="list_reminders", description="List pending reminders, local times, and numeric IDs.",
    input_schema=object_schema(), tier=Tier.AUTO,
)(reminders.list_reminders)

registry.register(
    name="cancel_reminder", description="Cancel a pending reminder by ID after confirmation.",
    input_schema=object_schema(required=("reminder_id",), reminder_id="integer"), tier=Tier.CONFIRM,
)(storage.cancel_reminder)


def blocked_action():
    raise ValueError("This tool is blocked.")


for name, description in (
    ("run_shell", "Running arbitrary shell commands is blocked."),
    ("delete_file", "Deleting user files is blocked."),
    ("send_message", "Sending messages to other people or services is blocked."),
):
    registry.register(
        name=name, description=description, input_schema=object_schema(), tier=Tier.BLOCKED,
    )(blocked_action)
