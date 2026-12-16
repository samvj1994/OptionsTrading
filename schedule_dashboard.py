"""Install or remove the macOS weekday schedule for the local dashboard."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / ".venv" / "bin" / "python"
AGENT_DIR = Path.home() / "Library" / "LaunchAgents"
LOG_DIR = Path.home() / "Library" / "Logs" / "OptionsTrading"
DOMAIN = f"gui/{os.getuid()}"
JOBS = {
    "com.samvj.OptionsTrading.start": {
        "filename": "com.samvj.OptionsTrading.start.plist",
        "arguments": [str(PYTHON), str(ROOT / "run_dashboard.py")],
        "hour": 9,
    },
    "com.samvj.OptionsTrading.stop": {
        "filename": "com.samvj.OptionsTrading.stop.plist",
        "arguments": [str(PYTHON), str(ROOT / "run_dashboard.py"), "--stop"],
        "hour": 16,
    },
}


def launchctl(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *arguments], check=check, text=True)


def install() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This scheduler installer is for macOS launchd.")
    if not PYTHON.is_file():
        raise SystemExit(f"Dashboard Python environment not found: {PYTHON}\nStart the dashboard once to create it, then run this installer again.")

    AGENT_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    for label, job in JOBS.items():
        path = AGENT_DIR / job["filename"]
        definition = {
            "Label": label,
            "ProgramArguments": job["arguments"],
            "WorkingDirectory": str(ROOT),
            "EnvironmentVariables": {
                "PORT": "8000",
                "API_PORT": "8765",
            },
            "StartCalendarInterval": [
                {"Weekday": weekday, "Hour": job["hour"], "Minute": 0}
                for weekday in range(1, 6)
            ],
            "StandardOutPath": str(LOG_DIR / f"{label}.log"),
            "StandardErrorPath": str(LOG_DIR / f"{label}.error.log"),
        }
        with path.open("wb") as output:
            plistlib.dump(definition, output)
        launchctl("bootout", DOMAIN, str(path), check=False)
        launchctl("enable", f"{DOMAIN}/{label}")
        launchctl("bootstrap", DOMAIN, str(path))

    print("Installed the weekday dashboard schedule (local Mac time): 9:00 AM start, 4:00 PM stop.")
    print("It will begin at the next scheduled start; it does not start immediately.")
    print(f"Logs: {LOG_DIR}")


def remove() -> None:
    if sys.platform != "darwin":
        raise SystemExit("This scheduler installer is for macOS launchd.")
    for label, job in JOBS.items():
        path = AGENT_DIR / job["filename"]
        launchctl("bootout", DOMAIN, str(path), check=False)
        launchctl("disable", f"{DOMAIN}/{label}", check=False)
        path.unlink(missing_ok=True)
    print("Removed the weekday dashboard schedule. The dashboard is not stopped by this command.")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"install", "remove"}:
        raise SystemExit("Usage: python3 schedule_dashboard.py install|remove")
    (install if sys.argv[1] == "install" else remove)()


if __name__ == "__main__":
    main()
