"""FL Studio installation discovery and process control (macOS)."""

import json
import subprocess
import time
from pathlib import Path

PROCESS_NAME = "OsxFL"
MIN_INPUT_RATE = 44100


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


def input_problem():
    """Why the default microphone would stall FL, or None if it looks fine.

    Bluetooth headsets run their microphone at 16 or 24 kHz. FL then opens with
    a "sample rate couldn't be set" warning and waits for a click, which nobody
    can give it while it is hidden.
    """
    try:
        r = subprocess.run(["system_profiler", "-json", "SPAudioDataType"],
                           capture_output=True, text=True, timeout=20)
        groups = json.loads(r.stdout)["SPAudioDataType"]
        for device in (d for g in groups for d in g.get("_items", [])):
            if device.get("coreaudio_default_audio_input_device") != "spaudio_yes":
                continue
            rate = float(device["coreaudio_device_srate"])
            if rate < MIN_INPUT_RATE:
                return (f"the Mac's microphone input is \"{device['_name']}\" at "
                        f"{rate:.0f} Hz, which FL Studio can't use. It would stop at a "
                        "warning on every project. Disconnect it, or choose another "
                        "input in System Settings > Sound > Input, then run again.")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    return None


def is_running():
    r = subprocess.run(["pgrep", "-x", PROCESS_NAME], capture_output=True)
    return r.returncode == 0


def wait_started(timeout):
    """Process id of FL once it is running, or None on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = subprocess.run(["pgrep", "-x", PROCESS_NAME], capture_output=True, text=True)
        if r.stdout.split():
            return int(r.stdout.split()[0])
        time.sleep(0.1)
    return None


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
