"""FL Studio installation discovery and process control (macOS)."""

import subprocess
import time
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
    pids = r.stdout.split()
    if not pids:
        return 0.0
    p = subprocess.run(["ps", "-o", "pcpu=", "-p", ",".join(pids)],
                       capture_output=True, text=True)
    return sum(float(v) for v in p.stdout.split())


def wait_closed(timeout, proc=None):
    """Wait until no FL process is left. Returns False on timeout.

    `proc` is polled along the way so an exited child doesn't linger as a zombie.
    """
    deadline = time.time() + timeout
    while is_running():
        if time.time() > deadline:
            return False
        if proc:
            proc.poll()
        time.sleep(0.1)
    return True


def kill(proc=None):
    """Quit FL, forcing it if it ignores the polite signal."""
    subprocess.run(["pkill", "-x", PROCESS_NAME], capture_output=True)
    if not wait_closed(5, proc):
        subprocess.run(["pkill", "-KILL", "-x", PROCESS_NAME], capture_output=True)
        wait_closed(5, proc)


def crashed_since(since):
    """Whether macOS wrote an FL crash report after the given time.

    `open -W` hides FL's exit status, so this is the only sign of a crash there.
    """
    reports = Path.home() / "Library/Logs/DiagnosticReports"
    return any(p.stat().st_mtime >= since for p in reports.glob(f"{PROCESS_NAME}*"))
