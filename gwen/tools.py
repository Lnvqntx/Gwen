import os
import stat
from datetime import datetime
from functools import partial
from pathlib import Path

from . import (
    app_policy, files, hands, mac, mac_eyes, phone, phone_eyes, reminders, search, storage, task_sessions, transfers, vision,
)
from .action_audit import record_action, record_open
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

def policy_auto(prepared):
    app = prepared.get("app")
    return isinstance(app, app_policy.AppEntry) and app.auto


registry.register(
    name="open_app",
    description=(
        "Open a Mac application by name or alias. Apps the owner's policy marks auto open directly; "
        "others ask for confirmation. If several apps match, ask the user which one."
    ),
    input_schema=object_schema(required=("name",), name="string"), tier=Tier.CONFIRM,
    prepare=mac.prepare_open_app, skip_confirmation=policy_auto, audit=record_open,
)(mac.open_app_entry)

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


registry.register(
    name="mac_frontmost_app", description="Read the name of the foreground Mac app.",
    input_schema=object_schema(), tier=Tier.AUTO,
)(mac_eyes.mac_frontmost_app)

registry.register(
    name="mac_describe_screen",
    description="Describe the current Mac screen. Set keep=true only if the user asks to keep the screenshot.",
    input_schema=object_schema(keep="boolean"), tier=Tier.CONFIRM, confirmation_note=vision.VISION_PERMISSION,
)(mac_eyes.mac_describe_screen)


for function, description, schema, tier, note in (
    (phone_eyes.phone_foreground_app, "Read the focused Android app package.",
     object_schema(), Tier.AUTO, ""),
    (phone_eyes.phone_describe_screen, "Describe Android's current screen. Set keep=true only when explicitly asked.",
     object_schema(keep="boolean"), Tier.CONFIRM, vision.VISION_PERMISSION),
    (phone.phone_status, "Check Android connection, model, version, and battery.",
     object_schema(), Tier.AUTO, ""),
    (phone.list_phone_apps, "List installed third-party Android packages.",
     object_schema(), Tier.AUTO, ""),
    (phone.phone_connect, "Connect to an already paired private IPv4 Android debugging endpoint.",
     object_schema(required=("address",), address="string"), Tier.CONFIRM, ""),
    (phone.phone_screenshot, "Save a screenshot in GwenWorkspace/phone.",
     object_schema(), Tier.CONFIRM, "This captures what is currently on the phone screen."),
    (phone.phone_push_file, "Copy a workspace file to Android Download/Gwen (10 MiB max).",
     object_schema(required=("filename",), filename="string", phone_filename="string"), Tier.CONFIRM, ""),
    (phone.phone_pull_file, "Copy a file from Android Download/Gwen to GwenWorkspace/phone (10 MiB max).",
     object_schema(required=("filename",), filename="string"), Tier.CONFIRM, ""),
):
    registry.register(
        name=function.__name__, description=description, input_schema=schema,
        tier=tier, confirmation_note=note,
    )(function)


# In quiet mode this runs without a prompt in auto apps and in unlisted apps that are not sensitive or
# blocked. Redaction is unchanged, and sensitive apps are refused as before.
registry.register(
    name="phone_read_ui", description="Read a redacted list of visible Android interface elements.",
    input_schema=object_schema(), tier=Tier.CONFIRM,
    confirmation_note="This reads screen text and may include private information.",
    prepare=hands.prepare_read_ui, skip_confirmation=hands.quiet_call,
)(phone_eyes.phone_read_ui)


# In quiet mode these run without a prompt unless a sensitive or blocked app is in front.
registry.register(
    name="phone_open_url", description="Open an HTTP or HTTPS URL on Android.",
    input_schema=object_schema(required=("url",), url="string"), tier=Tier.CONFIRM,
    prepare=hands.prepare_url, skip_confirmation=hands.quiet_call,
)(hands.open_url)

registry.register(
    name="phone_media",
    description="Send a media key: play, pause, next, previous, louder (volume up), or quieter (volume down).",
    input_schema=object_schema(required=("action",), action="string"), tier=Tier.CONFIRM,
    prepare=hands.prepare_media, skip_confirmation=hands.quiet_call,
)(hands.media)


registry.register(
    name="phone_open_app",
    description=(
        "Open an Android app from the owner's app policy by name, alias, or package. Apps marked auto open "
        "directly; others ask for confirmation. If several apps match, ask the user which one."
    ),
    input_schema=object_schema(required=("app",), app="string"), tier=Tier.CONFIRM,
    prepare=phone.prepare_open_app, skip_confirmation=policy_auto, audit=record_open,
)(phone.open_app_entry)


registry.register(
    name="send_file_to_phone_chat",
    description="Upload one file from GwenWorkspace to the current owner Discord DM, up to 8 MiB.",
    input_schema=object_schema(required=("filename",), filename="string"),
    tier=Tier.CONFIRM, prepare=transfers.prepare_upload,
    confirmation_note="This uploads the specified file to your Discord DM.",
)(transfers.send_file_to_phone_chat)


for action, description, schema in (
    ("tap_text", "Tap a uniquely matching clickable Android element by exact label.",
     object_schema(required=("text",), text="string")),
    ("tap_index", "Tap a clickable index in the latest Android UI snapshot.",
     object_schema(required=("index", "snapshot_id"), index="integer", snapshot_id="string")),
    ("type_text", "Type limited ASCII in an already-focused ordinary Android text field.",
     object_schema(required=("text",), text="string")),
    ("swipe", "Swipe up, down, left or right by a small, medium or large amount.",
     object_schema(required=("direction", "amount"), direction="string", amount="string")),
    ("back", "Send Android Back.", object_schema()),
    ("home", "Send Android Home.", object_schema()),
):
    registry.register(name=f"phone_{action}", description=description, input_schema=schema,
                      tier=Tier.CONFIRM, prepare=partial(hands.prepare, action), audit=record_action,
                      skip_confirmation=hands.quiet_plan)(hands.perform)


registry.register(
    name="start_task", description=(
        "Run a supervised phone task with a fixed goal, apps, and step budget. Use it for any phone request "
        "that needs more than two phone actions, such as texting someone. It opens the first app itself."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "allowed_apps": {"type": "array", "items": {"type": "string"}},
            "max_steps": {"type": "integer", "minimum": 1, "maximum": 15},
        },
        "required": ["goal", "allowed_apps"],
        "additionalProperties": False,
    },
    tier=Tier.CONFIRM, prepare=task_sessions.prepare_task, skip_confirmation=task_sessions.quiet_task,
)(task_sessions.start_task)


def blocked_action():
    raise ValueError("This tool is blocked.")


for name, description in (
    ("phone_shell", "Arbitrary ADB commands are blocked."),
    ("phone_install_app", "Installing Android apps is blocked."),
    ("phone_uninstall_app", "Uninstalling Android apps is blocked."),
    ("phone_tap", "Android taps are blocked."),
    ("phone_input_text", "Android text input is blocked."),
    ("phone_unlock", "Unlocking Android is blocked."),
    ("phone_sms", "Sending SMS is blocked."),
    ("phone_call", "Placing calls is blocked."),
    ("phone_tcpip", "ADB tcpip mode is blocked."),
    ("phone_factory_reset", "Factory reset is blocked."),
    ("run_shell", "Running arbitrary shell commands is blocked."),
    ("delete_file", "Deleting user files is blocked."),
    ("send_message", "Sending messages to other people or services is blocked."),
):
    registry.register(
        name=name, description=description, input_schema=object_schema(), tier=Tier.BLOCKED,
    )(blocked_action)
