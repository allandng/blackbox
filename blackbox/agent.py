from __future__ import annotations

import plistlib
import sys
from pathlib import Path

LABEL = "com.blackbox.daemon"


def install_agent() -> None:
    """Write a launchd agent plist for the daemon. Deliberately does NOT
    `launchctl bootstrap` it — starting an always-on collector is a decision
    the user makes, not a side effect of an install command."""
    logs = Path.home() / ".local/share/blackbox"
    logs.mkdir(parents=True, exist_ok=True)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "blackbox", "daemon"],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart on crash, not on clean exit
        "Nice": 10,
        "ProcessType": "Background",
        "StandardOutPath": str(logs / "daemon.log"),
        "StandardErrorPath": str(logs / "daemon.log"),
    }
    dest = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(plistlib.dumps(plist))
    print(f"wrote {dest}")
    print("enable:  launchctl bootstrap gui/$(id -u) " + str(dest))
    print("disable: launchctl bootout gui/$(id -u)/" + LABEL)
