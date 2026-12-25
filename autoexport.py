"""Full-quality exports without clicking: drives FL Studio's own Export dialog.

"HQ for all plugins" exists only in that dialog, so FL has to be on screen and
in front while this runs. Every step checks what is on screen before acting. If
the HQ setting can't be confirmed the export is refused, because a draft-quality
file is indistinguishable from a good one afterwards.
"""

import json
import subprocess
import time
from pathlib import Path

import flstudio

DRIVER = Path(__file__).with_name("fl_driver.js")
SHORTCUTS = {"wav": "command", "mp3": "command,shift"}  # with R; FL has none for flac/ogg
LOAD_TIMEOUT = 180
DIALOG_TIMEOUT = 20
SHORTCUT_EVERY = 10
SETTLED_CHECKS = 3
IDLE_CPU = 40.0
POLL = 1

PERMISSION_HELP = (
    "macOS isn't letting this app press FL Studio's buttons. In System Settings > "
    "Privacy & Security, allow it under Accessibility (and System Events under "
    "Automation, if listed), then run again. The app to allow is the one you "
    "started this from: FLP Render, or your terminal.")


class ExportError(Exception):
    """The dialog didn't behave as expected. `blocked`: FL never got as far as exporting."""

    def __init__(self, message, blocked=False):
        super().__init__(message)
        self.blocked = blocked


def drive(*args):
    try:
        r = subprocess.run(["osascript", "-l", "JavaScript", str(DRIVER), *map(str, args)],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ExportError(f"couldn't control FL Studio: {e}") from e
    if r.returncode != 0:
        raise ExportError(f"couldn't control FL Studio: {r.stderr.strip()[-200:]}")
    return json.loads(r.stdout)


def permission_problem():
    """Why FL can't be controlled, or None. Shows macOS's own prompt if needed."""
    try:
        return None if drive("trusted", "prompt") else PERMISSION_HELP
    except ExportError as e:
        return str(e)


def find(controls, role, *names, ids=()):
    """First control with this role whose identifier or (case-insensitive) name matches."""
    for c in controls:
        if c["role"] == role and (c["id"] in ids or
                                  c["name"].strip().lower() in names):
            return c
    return None


def save_panel(state):
    """The macOS save panel as {"name": field, "save": button}, or None."""
    for w in state["windows"]:
        field = find(w["controls"], "AXTextField", ids=("saveAsNameTextField",))
        button = find(w["controls"], "AXButton", "save", ids=("OKButton",))
        if field and button:
            return {"name": field, "save": button}
    return None


def render_dialog(state):
    """FL's export dialog as {"start": button, "hq": checkbox}, or None."""
    for w in state["windows"]:
        start = find(w["controls"], "AXButton", "start")
        hq = find(w["controls"], "AXCheckBox", "hq for all plugins")
        if start and hq:
            return {"start": start, "hq": hq}
    return None


def on_screen(state):
    names = [w["name"] for w in state["windows"] if w["name"]]
    return "windows open: " + (", ".join(names) or "none it can read")


def wait_for(pid, detect, what, timeout=None):
    deadline = time.time() + (timeout or DIALOG_TIMEOUT)
    while True:
        state = drive("state", pid)
        found = detect(state)
        if found:
            return found
        if time.time() > deadline:
            raise ExportError(f"{what} ({on_screen(state)})")
        time.sleep(POLL)


def open_save_panel(pid, fmt):
    """Press the export shortcut once FL has finished loading, until it reacts."""
    deadline = time.time() + LOAD_TIMEOUT
    settled, pressed = 0, 0
    while True:
        state = drive("state", pid)
        panel = save_panel(state)
        if panel:
            return panel
        now = time.time()
        if now > deadline:
            raise ExportError("FL didn't open its export window; it is probably waiting "
                              f"on a message ({on_screen(state)})", blocked=True)
        settled = settled + 1 if flstudio.cpu_percent() < IDLE_CPU else 0
        if state["windows"] and settled >= SETTLED_CHECKS and now - pressed > SHORTCUT_EVERY:
            drive("key", pid, "r", SHORTCUTS[fmt])
            pressed = now
        time.sleep(POLL)


def folder_field(state):
    """The path field of the save panel's "go to folder" sheet, or None."""
    for w in state["windows"]:
        field = find(w["controls"], "AXTextField", ids=("PathTextField",))
        if field:
            return field
    return None


def choose_target(pid, target):
    """Point the open save panel at `target`, whatever folder it opened in.

    Return is pressed only once the folder sheet is seen holding the right path:
    in the save panel itself it would save to whichever folder is showing.
    """
    folder = str(target.parent)
    drive("key", pid, "g", "command,shift")
    field = wait_for(pid, folder_field, "the save window didn't ask for a folder")
    drive("set", pid, field["path"], folder)
    wait_for(pid, lambda s: (f := folder_field(s)) and f["value"] == folder,
             "couldn't enter the export folder")
    drive("enter", pid)
    panel = wait_for(pid, lambda s: not folder_field(s) and save_panel(s),
                     "the save window didn't accept the folder")
    drive("set", pid, panel["name"]["path"], target.name)
    drive("press", pid, panel["save"]["path"])


def start_export(flp, fmt, pid):
    """Take an opened project to the point where FL is rendering at full quality."""
    open_save_panel(pid, fmt)
    choose_target(pid, flp.with_suffix("." + fmt))
    dialog = wait_for(pid, render_dialog,
                      "FL's export settings can't be read, so \"HQ for all plugins\" "
                      "can't be confirmed")
    if not dialog["hq"]["value"]:
        drive("press", pid, dialog["hq"]["path"])
        dialog = wait_for(pid, lambda s: (d := render_dialog(s)) and d["hq"]["value"] and d,
                          "couldn't turn on \"HQ for all plugins\"")
    drive("press", pid, dialog["start"]["path"])
