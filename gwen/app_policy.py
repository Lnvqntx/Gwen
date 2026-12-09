"""Owner-edited app policy for opening apps and fencing off sensitive ones.

The policy lives at ~/.gwen/app_policy.json. Gwen creates it once from the
bundled defaults and afterwards only reads it: no tool, chat command, or agent
action writes to it, so edits are by hand only.
"""
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
# Policy Mac app names come from the owner's own file, so they may contain dots (zoom.us).
MAC_APP = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,78}[A-Za-z0-9])?")
LABEL = re.compile(r"[^\x00-\x1f\x7f]{1,80}")
MAX_POLICY_BYTES = 256 * 1024
MIN_PARTIAL = 3
SECTIONS = {"phone": "package", "mac": "app"}
ENTRY_KEYS = {"name", "aliases", "open", "sensitive"}
# Top-level owner switches. Only the owner's hand edit of the file can change them.
OPTIONS = {"version", "quiet_mode", "unlisted_apps"}


@dataclass(frozen=True)
class AppEntry:
    name: str
    target: str  # Android package or Mac application name
    open: str
    sensitive: bool
    aliases: tuple[str, ...] = ()

    @property
    def package(self):
        return self.target

    @property
    def keys(self):
        return {key.casefold() for key in (self.name, self.target, *self.aliases)}

    @property
    def auto(self):
        return self.open == "auto" and not self.sensitive


@dataclass(frozen=True)
class Policy:
    phone: tuple[AppEntry, ...]
    mac: tuple[AppEntry, ...]
    warning: str = ""
    # quiet_mode: the owner's own command is the approval for low-risk phone actions.
    quiet_mode: bool = True
    # How phone apps missing from the policy are treated for taps, swipes and typing.
    unlisted_apps: str = "auto"

    def phone_entry(self, package):
        folded = package.casefold()
        return next((entry for entry in self.phone if entry.target.casefold() == folded), None)


class PolicyError(ValueError):
    pass


def policy_path():
    return Path.home() / ".gwen" / "app_policy.json"


def defaults_path():
    return Path(__file__).with_name("default_app_policy.json")


def install_defaults():
    """Create the user policy from bundled defaults if it is missing. Never overwrites."""
    path = policy_path()
    if os.path.lexists(path):
        return False
    path.parent.mkdir(mode=0o700, exist_ok=True)
    data = defaults_path().read_bytes()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as file:
        file.write(data)
    return True


def parse(data):
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise PolicyError("it is not valid UTF-8 JSON") from None
    if not isinstance(document, dict) or not set(SECTIONS) <= set(document) or not set(document) <= {*SECTIONS, *OPTIONS}:
        raise PolicyError('it needs exactly a "phone" list and a "mac" list')
    quiet_mode = document.get("quiet_mode", True)
    unlisted_apps = document.get("unlisted_apps", "auto")
    if type(quiet_mode) is not bool:
        raise PolicyError('"quiet_mode" must be true or false')
    if unlisted_apps not in ("auto", "ask"):
        raise PolicyError('"unlisted_apps" must be "auto" or "ask"')
    sections = {}
    for section, target_key in SECTIONS.items():
        entries = document[section]
        if not isinstance(entries, list):
            raise PolicyError(f'"{section}" must be a list')
        parsed = []
        for number, entry in enumerate(entries, 1):
            where = f"{section} entry {number}"
            if not isinstance(entry, dict) or set(entry) - {*ENTRY_KEYS, target_key} or not {"name", target_key} <= set(entry):
                raise PolicyError(f'{where} needs "name" and "{target_key}" and only known keys')
            name, target = entry["name"], entry[target_key]
            aliases = entry.get("aliases", [])
            open_mode = entry.get("open", "ask")
            sensitive = entry.get("sensitive", False)
            pattern = PACKAGE if section == "phone" else MAC_APP
            if not isinstance(name, str) or not LABEL.fullmatch(name) or not name.strip():
                raise PolicyError(f"{where} has an invalid name")
            if not isinstance(target, str) or not pattern.fullmatch(target) or ".." in target:
                raise PolicyError(f'{where} has an invalid "{target_key}"')
            if not isinstance(aliases, list) or not all(
                isinstance(alias, str) and LABEL.fullmatch(alias) and alias.strip() for alias in aliases
            ):
                raise PolicyError(f"{where} has invalid aliases")
            if open_mode not in ("auto", "ask") or type(sensitive) is not bool:
                raise PolicyError(f'{where} needs open "auto" or "ask" and sensitive true or false')
            parsed.append(AppEntry(name.strip(), target, open_mode, sensitive, tuple(a.strip() for a in aliases)))
        sections[section] = tuple(parsed)
    return Policy(sections["phone"], sections["mac"], quiet_mode=quiet_mode, unlisted_apps=unlisted_apps)


def bundled():
    return parse(defaults_path().read_bytes())


def read_user_file(path):
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise PolicyError("it is not a regular file")
    if info.st_size > MAX_POLICY_BYTES:
        raise PolicyError("it is larger than 256 KiB")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        return file.read(MAX_POLICY_BYTES + 1)


def load():
    """Return the effective policy. Never raises for a bad user file."""
    defaults = bundled()
    path = policy_path()
    try:
        data = read_user_file(path)
    except FileNotFoundError:
        return defaults
    except PolicyError as exc:
        reason = str(exc)
    except OSError:
        reason = "it could not be read"
    else:
        try:
            return parse(data)
        except PolicyError as exc:
            reason = str(exc)
    # Fail safe: known apps still resolve, every open asks, and the bundled sensitive list applies.
    warning = (
        f"Your app policy at ~/.gwen/app_policy.json is invalid ({reason}). "
        "Until you fix it by hand, every app open asks for approval and the default sensitive list applies."
    )
    ask_only = lambda entries: tuple(
        AppEntry(entry.name, entry.target, "ask", entry.sensitive, entry.aliases) for entry in entries
    )
    # An invalid file also turns quiet mode off and makes unlisted apps ask.
    return Policy(ask_only(defaults.phone), ask_only(defaults.mac), warning, quiet_mode=False, unlisted_apps="ask")


def legacy_phone_apps():
    """Entries from gwen/phone_apps.json, kept as an open="ask" fallback."""
    try:
        names = json.loads(Path(__file__).with_name("phone_apps.json").read_text(encoding="utf-8"))
        if not isinstance(names, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) or not PACKAGE.fullmatch(value)
            for key, value in names.items()
        ):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError("Check the app allowlist in gwen/phone_apps.json.") from None
    return tuple(AppEntry(key, value, "ask", False) for key, value in names.items())


def match(entries, query):
    if not isinstance(query, str) or not query.strip() or len(query) > 120:
        raise ValueError("Provide an app name of 1–120 characters.")
    folded = query.strip().casefold()
    exact = [entry for entry in entries if folded in entry.keys]
    if not exact and len(folded) >= MIN_PARTIAL:
        exact = [
            entry for entry in entries
            if any(folded in key for key in (entry.name.casefold(), *(alias.casefold() for alias in entry.aliases)))
        ]
    unique = list({entry.target: entry for entry in exact}.values())
    if len(unique) > 1:
        names = ", ".join(sorted({entry.name for entry in unique})[:10])
        raise ValueError(f"More than one app matches. Which one did you mean: {names}?")
    return unique[0] if unique else None


def resolve_phone(query, policy=None):
    policy = policy or load()
    entry = match(policy.phone, query)
    if entry is None:
        entry = match(legacy_phone_apps(), query)
        if entry is not None and entry.target in sensitive_packages(policy):
            entry = AppEntry(entry.name, entry.target, "ask", True, entry.aliases)
    if entry is None:
        raise ValueError("That app is not in your app policy (~/.gwen/app_policy.json) or gwen/phone_apps.json.")
    return entry


def resolve_mac(query, policy=None):
    return match((policy or load()).mac, query)


def sensitive_packages(policy=None):
    return frozenset(entry.target.casefold() for entry in (policy or load()).phone if entry.sensitive)


def sensitive_mac_names(policy=None):
    return frozenset(key for entry in (policy or load()).mac if entry.sensitive for key in entry.keys)


def groups(entries):
    result = {"auto": [], "ask": [], "blocked": []}
    for entry in entries:
        result["blocked" if entry.sensitive else entry.open].append(entry)
    return result


def summary(policy=None):
    policy = policy or load()
    lines = [policy.warning] if policy.warning else []
    titles = {"auto": "Open without asking", "ask": "Ask first", "blocked": "Sensitive (ask to open; no screen reads or actions)"}
    for section, title in (("phone", "Phone apps"), ("mac", "Mac apps")):
        lines.append(f"{title}:")
        for group, entries in groups(getattr(policy, section)).items():
            names = ", ".join(entry.name + (f" ({', '.join(entry.aliases)})" if entry.aliases else "") for entry in entries)
            lines.append(f"- {titles[group]}: {names or 'none'}")
    lines.append(f"Quiet mode: {'on' if policy.quiet_mode else 'off'}. Unlisted phone apps: {policy.unlisted_apps}.")
    lines.append("Edit ~/.gwen/app_policy.json by hand to change this list.")
    return "\n".join(lines)
