"""Rendering passes: headless and full-quality FL launches, stall/hang handling, stem cleanup."""

import contextlib
import glob
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import autoexport
import flstudio
from library import trash

HANG_GRACE = 60
DONE_STABLE = 10
LOAD_GRACE = 20
STALL_WINDOW = 20
STALL_CPU = 40.0
CHECK_EVERY = 2
CRASH_REPORT_GRACE = 1
STALLED = "stalled at load (FL is probably waiting on a message, often a missing plugin)"


@contextlib.contextmanager
def staged(flp):
    """Yield a copy of the project in a private folder where FL can write freely.

    FL writes its output next to the project it opens, so rendering the original
    would overwrite or mix with the user's own exports. The neighbouring files
    are linked in so samples stored beside the project still resolve. The copy's
    name has no spaces, which FL's command-line parser can't handle.
    """
    with tempfile.TemporaryDirectory(prefix="flprender_", dir="/tmp") as td:
        stage = Path(td)
        for p in flp.parent.iterdir():
            # not Backup: FL would write its autosaves through the link
            if p.suffix.lower() != ".flp" and p.name != "Backup":
                (stage / p.name).symlink_to(p)
        copy = stage / f"flprender-{uuid.uuid4().hex[:8]}.flp"
        shutil.copyfile(flp, copy)
        yield copy


def written_files(flp, fmt, since=0):
    """Files of this format that FL has written for the project, optionally since a time."""
    paths = [flp.with_suffix("." + fmt),
             *flp.parent.glob(f"{glob.escape(flp.stem)}_*.{fmt}")]
    return [p for p in paths if p.exists() and p.stat().st_mtime >= since]


def pick_mixdown(flp, fmt, files):
    """Split written files into (mixdown, stems).

    With 'Split mixer tracks' on, FL writes one file per insert and _Master is
    the full mixdown. The mixdown is None until it exists.
    """
    single = flp.with_suffix("." + fmt)
    master = flp.parent / f"{flp.stem}_Master.{fmt}"
    if single in files:
        return single, []
    if master in files:
        return master, [p for p in files if p != master]
    return None, []


def deliver(src, target):
    """Move a finished file into place without ever exposing half of it."""
    part = target.with_name(f".{target.name}.part")
    shutil.move(str(src), str(part))
    os.replace(part, target)


def save_stems(stems, prefix, flp):
    stem_dir = flp.parent / f"{flp.stem}_stems"
    stem_dir.mkdir(exist_ok=True)
    for p in stems:
        deliver(p, stem_dir / (flp.stem + p.name[len(prefix):]))
    return f"split render: kept _Master, moved {len(stems)} stems to {stem_dir.name}/"


def settled(files, now):
    """Whether FL has finished writing: untouched for a while, and FL is idle."""
    stable = now - max(p.stat().st_mtime for p in files)
    return stable > HANG_GRACE or (stable > DONE_STABLE
                                   and flstudio.cpu_percent() < STALL_CPU)


def finish(proc):
    """Kill FL and reap the launcher."""
    flstudio.kill(proc)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def render_pass(flp, fmt, timeout, hidden):
    """One FL launch rendering one format next to the (staged) project.

    Returns (status, message) where status is "ok", "blocked" (stalled at load
    on a modal dialog; skip, don't retry), "suspect" (output exists but FL
    crashed, so it may be cut short) or "error".
    FL sometimes never exits after finishing: once output has been stable for
    HANG_GRACE seconds it is treated as done and FL is killed.
    """
    if hidden:
        cmd = ["open", "-Wgj", "-a", flstudio.app_path, "--args",
               "-R", str(flp), "-E" + fmt]
    else:
        cmd = [flstudio.binary(), "-R", str(flp), "-E" + fmt]

    # the previous FL may still be shutting down
    if not flstudio.wait_closed(10):
        flstudio.kill()
    start = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        idle_since = None
        while True:
            try:
                proc.wait(timeout=CHECK_EVERY)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.time()
            files = written_files(flp, fmt)
            if sys.stdout.isatty():
                state = "writing" if files else "rendering"
                sys.stdout.write(f"\r      {state} {fmt}… {int(now - start)}s ")
                sys.stdout.flush()
            if not files and now - start > LOAD_GRACE:
                if flstudio.cpu_percent() < STALL_CPU:
                    if idle_since is None:
                        idle_since = now
                    elif now - idle_since > STALL_WINDOW:
                        finish(proc)
                        return "blocked", STALLED
                else:
                    idle_since = None
            if now - start > timeout:
                idle = flstudio.cpu_percent() < STALL_CPU
                finish(proc)
                if files:
                    return "error", f"timed out after {timeout}s while writing {fmt}"
                if idle:
                    return "blocked", STALLED
                return "error", f"timed out after {timeout}s while still busy"
            if files and settled(files, now):
                finish(proc)
                return "ok", "rendered (FL hung after finishing and was killed)"
    except BaseException:
        finish(proc)
        raise

    if hidden:
        time.sleep(CRASH_REPORT_GRACE)
        crashed = flstudio.crashed_since(start)
    else:
        crashed = proc.returncode != 0
    if pick_mixdown(flp, fmt, written_files(flp, fmt))[0]:
        if crashed:
            return "suspect", f"FL crashed; the {fmt} may be cut short"
        return "ok", "rendered"
    return "error", f"FL {'crashed' if crashed else 'exited'} but produced no {fmt} file"


def auto_pass(flp, fmt, timeout):
    """One FL launch exporting one format at full quality, through FL's own dialog.

    Same statuses as render_pass. FL stays open after an export, so the render is
    over once the file has stopped growing and FL is idle. `timeout` limits how
    long the file may go without growing, since high-quality renders can be slow.
    """
    if not flstudio.wait_closed(10):
        flstudio.kill()
    subprocess.run(["open", "-a", flstudio.app_path, str(flp)], capture_output=True)
    try:
        pid = flstudio.wait_started(30)
        if not pid:
            return "error", "FL Studio didn't start"
        try:
            autoexport.start_export(flp, fmt, pid)
        except autoexport.ExportError as e:
            if not flstudio.is_running():
                return "error", "FL crashed before exporting"
            return ("blocked" if e.blocked else "error"), str(e)

        progress = time.time()
        while True:
            files = written_files(flp, fmt)
            if not flstudio.is_running():
                if pick_mixdown(flp, fmt, files)[0]:
                    return "suspect", f"FL crashed; the {fmt} may be cut short"
                return "error", f"FL crashed but produced no {fmt} file"
            now = time.time()
            progress = max([progress, *(p.stat().st_mtime for p in files)])
            if pick_mixdown(flp, fmt, files)[0] and settled(files, now):
                return "ok", "rendered"
            if now - progress > timeout:
                return "error", f"no progress on the {fmt} for {timeout}s"
            time.sleep(CHECK_EVERY)
    finally:
        flstudio.kill()


def render(flp, outputs, timeout, hidden=True, keep_stems=False, accept_suspect=False,
           full_quality=False):
    """Render one project. Returns (status, seconds, message).

    `outputs` maps each format to its final path. Nothing outside the staging
    folder is touched until every format has rendered. A "suspect" render is
    delivered only with accept_suspect and never over an existing track;
    otherwise it is reported as an error.

    With full_quality FL is on screen and its Export dialog is driven for us.

    Only one format per FL launch (multi-format renders hang FL); mp3 is
    derived from the wav with lame when both are requested.
    """
    start = time.time()

    def result(status, msg):
        return status, time.time() - start, msg

    fl_formats = list(outputs)
    lame = shutil.which("lame")
    mp3_via_lame = lame and "mp3" in fl_formats and "wav" in fl_formats
    if mp3_via_lame:
        fl_formats.remove("mp3")

    notes, done, all_stems, suspect = [], {}, [], False
    try:
        with staged(flp) as copy:
            for fmt in fl_formats:
                if full_quality:
                    status, msg = auto_pass(copy, fmt, timeout)
                else:
                    status, msg = render_pass(copy, fmt, timeout, hidden)
                if status == "suspect":
                    suspect = True
                elif status != "ok":
                    return result(status, f"{fmt}: {msg}")
                if msg != "rendered":
                    notes.append(msg)
                done[fmt], stems = pick_mixdown(copy, fmt, written_files(copy, fmt))
                all_stems += stems

            if suspect and (not accept_suspect
                            or any(p.exists() for p in outputs.values())):
                return result("error", "; ".join(notes) + " — not saved")

            if mp3_via_lame:
                done["mp3"] = copy.with_suffix(".mp3")
                r = subprocess.run([lame, "--silent", "-V2",
                                    str(done["wav"]), str(done["mp3"])],
                                   capture_output=True, text=True)
                if r.returncode != 0:
                    return result("error", f"lame failed: {r.stderr.strip()[:200]}")

            if all_stems and keep_stems:
                notes.append(save_stems(all_stems, copy.stem, flp))
            elif all_stems:
                notes.append("split render: kept _Master as the mixdown, "
                             f"dropped {len(all_stems)} stems")
            for fmt, path in done.items():
                deliver(path, outputs[fmt])
    except OSError as e:
        return result("error", str(e))
    return result("suspect" if suspect else "ok", "; ".join(notes) or "ok")


def gui_export(flp, outputs, keep_stems, poll_timeout):
    """Open a project in FL for a full-quality manual export; wait for output.

    The original project is opened, not a copy, so edits saved in FL are kept.
    Returns (status, message); a newline on stdin skips the current project.
    """
    with tempfile.TemporaryDirectory(prefix="flprender_", dir="/tmp") as td:
        link = Path(td) / "proj"
        link.symlink_to(flp.parent)

        start = time.time()
        subprocess.run(["open", "-a", flstudio.app_path, str(link / flp.name)],
                       capture_output=True)
        fmt_list = "/".join(outputs)
        print(f"\n    FL is opening this project. Export it to {fmt_list} "
              f'(File -> Export), keep "HQ for all plugins" ON,\n'
              f"    and save as \"{flp.stem}\" in its own folder.")
        print("    Waiting for the file to appear...  (press Enter to skip)",
              flush=True)

        watch_stdin = True
        while True:
            now = time.time()
            files = {f: written_files(flp, f, start) for f in outputs}
            written = [p for group in files.values() for p in group]
            if all(pick_mixdown(flp, f, files[f])[0] for f in outputs):
                # the file appears when the export starts, so wait for it to settle
                if settled(written, now):
                    break
            if now - start > poll_timeout and not written:
                flstudio.kill()
                return "error", f"no export detected within {poll_timeout}s"
            if watch_stdin and select.select([sys.stdin], [], [], CHECK_EVERY)[0]:
                if sys.stdin.readline():
                    flstudio.kill()
                    return "skipped", "skipped by user"
                watch_stdin = False
            elif not watch_stdin:
                time.sleep(CHECK_EVERY)

    flstudio.kill()
    notes = []
    for fmt, target in outputs.items():
        mixdown, stems = pick_mixdown(flp, fmt, files[fmt])
        if stems and keep_stems:
            notes.append(save_stems(stems, flp.stem, flp))
        elif stems:
            for p in stems:
                trash(p)
            notes.append("split render: kept _Master as the mixdown, "
                         f"moved {len(stems)} stems to the Trash")
        deliver(mixdown, target)
    return "ok", "; ".join(notes) or "exported"
