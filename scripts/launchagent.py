import os
import plistlib
import subprocess
import sys
from pathlib import Path

LABEL = "io.github.lnvqntx.gwen"


def launchctl(*arguments, **options):
    return subprocess.run(["/bin/launchctl", *arguments], **options)


def main(action, uv):
    if sys.platform != "darwin":
        raise SystemExit("LaunchAgent installation requires macOS.")
    if os.getuid() == 0:
        raise SystemExit("Run this as your signed-in Mac user.")
    root = Path.cwd().resolve()
    if not (root / "gwen" / "__main__.py").is_file():
        raise SystemExit("Run this script from the Gwen folder.")
    folder = Path.home() / "Library" / "LaunchAgents"
    plist = folder / f"{LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if launchctl("print", service, capture_output=True).returncode == 0:
        launchctl("bootout", service, check=True)
    if action == "uninstall":
        plist.unlink(missing_ok=True)
        print("Gwen LaunchAgent removed.")
        return

    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": LABEL,
        "ProgramArguments": [str(Path(uv).absolute()), "run", "--locked", "--no-sync",
                             "--extra", "discord", "python", "-m", "gwen", "--discord"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }
    with plist.open("wb") as file:
        plistlib.dump(payload, file)
    launchctl("enable", service, check=True)
    launchctl("bootstrap", domain, str(plist), check=True)
    print("Gwen LaunchAgent installed. See gwen-tools.log in this folder.")


if __name__ == "__main__":
    main(*sys.argv[1:])
