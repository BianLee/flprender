"""FL Studio installation discovery and process control (macOS)."""

import subprocess
from pathlib import Path

PROCESS_NAME = "OsxFL"


def installed_apps():
    """All installed FL Studio versions, newest first."""
    apps = []
    for app in Path("/Applications").glob("FL Studio*.app"):
        suffix = app.stem.replace("FL Studio", "").strip()
        try:
            apps.append((int(suffix), app))
        except ValueError:
            apps.append((0, app))
    return [str(app) for _, app in sorted(apps, reverse=True)]


_apps = installed_apps()
app_path = _apps[0] if _apps else "/Applications/FL Studio 2024.app"


def set_app_path(path):
    global app_path
    app_path = path


def binary():
    return f"{app_path}/Contents/MacOS/{PROCESS_NAME}"


def is_running():
    r = subprocess.run(["pgrep", "-x", PROCESS_NAME], capture_output=True)
    return r.returncode == 0


def cpu_percent():
    """Total CPU% across FL processes; a render pegs this, a stuck dialog idles."""
    r = subprocess.run(["pgrep", "-x", PROCESS_NAME], capture_output=True, text=True)
    total = 0.0
    for pid in r.stdout.split():
        p = subprocess.run(["ps", "-o", "pcpu=", "-p", pid],
                           capture_output=True, text=True)
        try:
            total += float(p.stdout.strip())
        except ValueError:
            pass
    return total


def kill():
    subprocess.run(["pkill", "-x", PROCESS_NAME], capture_output=True)
