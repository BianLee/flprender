"""Rendering passes: headless FL launches, stall/hang handling, stem cleanup."""

import glob
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import flstudio

HANG_GRACE = 60
DONE_STABLE = 10
LOAD_GRACE = 20
STALL_WINDOW = 20
STALL_CPU = 40.0


def split_stems(flp, fmt):
    return sorted(flp.parent.glob(f"{glob.escape(flp.stem)}_*." + fmt))


def fresh_output(flp, fmt, since):
    """Primary output path if a fresh render exists (single file or _Master stem)."""
    single = flp.with_suffix("." + fmt)
    if single.exists() and single.stat().st_mtime >= since:
        return single
    master = flp.parent / f"{flp.stem}_Master.{fmt}"
    if master.exists() and master.stat().st_mtime >= since:
        return master
    return None


def render_pass(flp, fmt, timeout, hidden):
    """One FL launch rendering one format.

    Returns (status, message) where status is "ok", "blocked" (stalled at load
    on a modal dialog; skip, don't retry) or "error". FL's CLI parser breaks on
    paths with spaces, so the project is reached through a space-free symlink.
    FL sometimes never exits after finishing: once output has been stable for
    HANG_GRACE seconds it is treated as done and FL is killed.
    """
    with tempfile.TemporaryDirectory(prefix="flprender_", dir="/tmp") as td:
        link = Path(td) / "proj"
        link.symlink_to(flp.parent)
        safe_flp = link / flp.name

        if hidden:
            cmd = ["open", "-Wgj", "-a", flstudio.app_path, "--args",
                   "-R", str(safe_flp), "-E" + fmt]
        else:
            cmd = [flstudio.binary(), "-R", str(safe_flp), "-E" + fmt]

        start = time.time()
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        idle_since = None
        while True:
            if proc.poll() is not None:
                break
            now = time.time()
            out = fresh_output(flp, fmt, start)
            if sys.stdout.isatty():
                state = "writing" if out else "rendering"
                sys.stdout.write(f"\r      {state} {fmt}… {int(now - start)}s ")
                sys.stdout.flush()
            if not out and now - start > LOAD_GRACE:
                if flstudio.cpu_percent() < STALL_CPU:
                    if idle_since is None:
                        idle_since = now
                    elif now - idle_since > STALL_WINDOW:
                        flstudio.kill()
                        proc.wait(timeout=15)
                        return "blocked", "blocked at load (missing plugin/sample)"
                else:
                    idle_since = None
            if now - start > timeout:
                idle = flstudio.cpu_percent() < STALL_CPU
                flstudio.kill()
                proc.wait(timeout=15)
                if out:
                    return "error", f"timed out after {timeout}s (partial {fmt} left on disk)"
                if idle:
                    return "blocked", "blocked at load (missing plugin/sample)"
                return "error", f"timed out after {timeout}s while still busy"
            if out:
                stable = now - out.stat().st_mtime
                if stable > HANG_GRACE or (stable > DONE_STABLE
                                           and flstudio.cpu_percent() < STALL_CPU):
                    flstudio.kill()
                    proc.wait(timeout=15)
                    return "ok", "rendered (FL hung after finishing and was killed)"
            time.sleep(2)

    if fresh_output(flp, fmt, start):
        return "ok", "rendered"
    return "error", f"FL exited but produced no {fmt} file"


def normalize_output(flp, fmt, keep_stems):
    """Collapse a 'Split mixer tracks' render to one <name>.<ext> file."""
    single = flp.with_suffix("." + fmt)
    master = flp.parent / f"{flp.stem}_Master.{fmt}"
    if single.exists() or not master.exists():
        return ""

    stems = [p for p in split_stems(flp, fmt) if p != single]
    master.rename(single)
    others = [p for p in stems if p != master and p.exists()]
    if keep_stems:
        stem_dir = flp.parent / f"{flp.stem}_stems"
        stem_dir.mkdir(exist_ok=True)
        for p in others:
            p.rename(stem_dir / p.name)
        return f"split render: kept _Master, moved {len(others)} stems to {stem_dir.name}/"
    for p in others:
        p.unlink()
    return f"split render: kept _Master as the mixdown, removed {len(others)} stems"


def render(flp, formats, timeout, hidden=True, keep_stems=False):
    """Render one project to all requested formats. Returns (status, seconds, message).

    Only one format per FL launch (multi-format renders hang FL); mp3 is
    derived from the wav with lame when both are requested.
    """
    start = time.time()
    fl_formats = list(formats)
    lame = shutil.which("lame")
    mp3_via_lame = lame and "mp3" in fl_formats and "wav" in fl_formats
    if mp3_via_lame:
        fl_formats.remove("mp3")

    notes = []
    for fmt in fl_formats:
        status, msg = render_pass(flp, fmt, timeout, hidden)
        if status != "ok":
            return status, time.time() - start, f"{fmt}: {msg}"
        if msg != "rendered":
            notes.append(msg)
        note = normalize_output(flp, fmt, keep_stems)
        if note:
            notes.append(note)
        time.sleep(1)

    if mp3_via_lame:
        r = subprocess.run([lame, "--silent", "-V2",
                            str(flp.with_suffix(".wav")),
                            str(flp.with_suffix(".mp3"))],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return "error", time.time() - start, f"lame failed: {r.stderr.strip()[:200]}"

    return "ok", time.time() - start, "; ".join(notes) or "ok"


def gui_export(flp, formats, keep_stems, poll_timeout):
    """Open a project in FL for a full-quality manual export; wait for output.

    Returns (status, message); a newline on stdin skips the current project.
    """
    with tempfile.TemporaryDirectory(prefix="flprender_", dir="/tmp") as td:
        link = Path(td) / "proj"
        link.symlink_to(flp.parent)
        safe_flp = link / flp.name

        start = time.time()
        subprocess.run(["open", "-a", flstudio.app_path, str(safe_flp)],
                       capture_output=True)
        fmt_list = "/".join(formats)
        print(f"\n    FL is opening this project. Export it to {fmt_list} "
              f'(File -> Export), keep "HQ for all plugins" ON,\n'
              f"    and save as \"{flp.stem}\" in its own folder.")
        print("    Waiting for the file to appear...  (press Enter to skip)")

        while True:
            if all(fresh_output(flp, f, start) for f in formats):
                break
            if time.time() - start > poll_timeout:
                flstudio.kill()
                return "error", f"no export detected within {poll_timeout}s"
            if select.select([sys.stdin], [], [], 2)[0]:
                sys.stdin.readline()
                flstudio.kill()
                return "skipped", "skipped by user"

    notes = []
    for f in formats:
        note = normalize_output(flp, f, keep_stems)
        if note:
            notes.append(note)
    flstudio.kill()
    time.sleep(2)
    return "ok", "; ".join(notes) or "exported"
