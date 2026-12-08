import json
from pathlib import Path

from . import app_policy


def blocklist(section):
    try:
        path = Path(__file__).with_name("sensitive_apps.json")
        values = json.loads(path.read_text(encoding="utf-8"))[section]
        if not isinstance(values, list) or not all(isinstance(value, str) and value.strip() for value in values):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError("Screen access refused. Check gwen/sensitive_apps.json.") from None
    return tuple(value.strip().casefold() for value in values)


def check_mac(name, bundle_id):
    name = name.strip().casefold()
    if (
        name in blocklist("mac_names") or bundle_id.strip().casefold() in blocklist("mac_bundle_ids")
        or name in app_policy.sensitive_mac_names()
    ):
        raise ValueError("Screen access refused while a sensitive Mac app is in the foreground.")


def check_android(package):
    package = package.strip().casefold()
    packages = blocklist("android_packages")
    keywords = blocklist("android_keywords")
    if (
        package in packages or any(keyword in package for keyword in keywords)
        or package in app_policy.sensitive_packages()
    ):
        raise ValueError("Screen access refused while a sensitive Android app is in the foreground.")
