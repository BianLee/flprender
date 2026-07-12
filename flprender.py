#!/usr/bin/env python3
"""
flprender — batch-render FL Studio (.flp) projects to audio on macOS.

Run bare and it asks for everything: which folder to scan, where the rendered
files should go, and headless vs GUI mode.

  python3 flprender.py

All output is collected into one destination folder, and a localhost player
page serves it so each new render can be played in the browser as it lands.
Already-rendered projects (audio in dest newer than the .flp) are skipped, so
re-running resumes after interruption.

  python3 flprender.py <root> --dest ~/Desktop/rendered_beats  # no questions
  python3 flprender.py --check <root>          # scan for missing samples only
  python3 flprender.py --serve --dest DIR      # just serve the player page
  python3 flprender.py --dry-run <root>        # list what would render
"""

import argparse
import glob
import http.server
import json
import os
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

FL_PROC = "OsxFL"
BACKUP_MARKERS = ("autosaved at", "overwritten at")


def installed_fl_apps():
    """All installed FL Studio versions, newest first.

    Handles both old numbering ('FL Studio 20/21') and year naming
    ('FL Studio 2024', 'FL Studio 2025', ...): the numeric suffix sorts both
    schemes correctly since years dwarf the old version numbers.
    """
    apps = []
    for app in Path("/Applications").glob("FL Studio*.app"):
        suffix = app.stem.replace("FL Studio", "").strip()
        try:
            apps.append((int(suffix), app))
        except ValueError:
            apps.append((0, app))  # unversioned name — sort last
    return [str(app) for _, app in sorted(apps, reverse=True)]


_APPS = installed_fl_apps()
FL_APP = _APPS[0] if _APPS else "/Applications/FL Studio 2024.app"

# path macros FL uses inside .flp sample references
FLP_PATH_MACROS = {
    "%FLStudioFactoryData%": FL_APP + "/Contents/Resources/FL",
}


def flp_events(data):
    """Yield (event_id, payload) from an FLP file's event stream."""
    if data[:4] != b"FLhd":
        raise ValueError("not an FLP file")
    hdr_len = struct.unpack("<I", data[4:8])[0]
    pos = 8 + hdr_len
    if data[pos:pos + 4] != b"FLdt":
        raise ValueError("FLdt chunk not found")
    pos += 8
    end = len(data)
    while pos < end:
        eid = data[pos]; pos += 1
        if eid < 64:
            payload = data[pos:pos + 1]; pos += 1
        elif eid < 128:
            payload = data[pos:pos + 2]; pos += 2
        elif eid < 192:
            payload = data[pos:pos + 4]; pos += 4
        else:
            size = 0; shift = 0
            while True:
                b = data[pos]; pos += 1
                size |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
            payload = data[pos:pos + size]; pos += size
        yield eid, payload


def missing_samples(flp):
    """Parse a .flp and return referenced sample paths that don't exist on disk.

    Event 196 in the FLP event stream holds each sampler channel's file path
    (UTF-16LE in FL 12+). Known FL path macros are expanded; paths using
    unknown macros are assumed present (avoids false alarms). Validated
    against FL's own 'N samples could not be located' dialog count.
    Returns None if the file can't be parsed (corrupt/unexpected format).
    """
    try:
        data = flp.read_bytes()
        missing, seen = [], set()
        for eid, payload in flp_events(data):
            if eid != 196:
                continue
            try:
                p = payload.decode("utf-16-le").rstrip("\x00")
            except UnicodeDecodeError:
                p = payload.decode("latin-1").rstrip("\x00")
            if not p or p in seen:
                continue
            seen.add(p)
            expanded = p
            for macro, root in FLP_PATH_MACROS.items():
                expanded = expanded.replace(macro, root)
            if expanded.startswith("%"):  # unknown macro — assume FL resolves it
                continue
            if not Path(expanded).exists():
                missing.append(p)
        return missing
    except Exception:
        return None


def find_projects(roots, include_backups):
    seen = set()
    for root in roots:
        p = Path(root)
        # allow passing a single .flp file, not just a folder to scan
        candidates = [p] if p.is_file() and p.suffix == ".flp" else sorted(p.rglob("*.flp"))
        for flp in candidates:
            if flp in seen:
                continue
            seen.add(flp)
            if not include_backups:
                if "Backup" in flp.parts:
                    continue
                if any(m in flp.name for m in BACKUP_MARKERS):
                    continue
            yield flp


def output_paths(flp, formats):
    return [flp.with_suffix("." + f) for f in formats]


def fl_running():
    r = subprocess.run(["pgrep", "-x", FL_PROC], capture_output=True)
    return r.returncode == 0


def fl_cpu():
    """Total CPU% across FL processes, or 0.0 if not running.

    A rendering FL pegs the CPU (100%+); an FL sitting on a modal dialog
    (e.g. the 'missing samples/plugin' load prompt) idles near 0-5%. This is
    how we tell a stalled project from a slow one.
    """
    r = subprocess.run(["pgrep", "-x", FL_PROC], capture_output=True, text=True)
    total = 0.0
    for pid in r.stdout.split():
        p = subprocess.run(["ps", "-o", "pcpu=", "-p", pid], capture_output=True, text=True)
        try:
            total += float(p.stdout.strip())
        except ValueError:
            pass
    return total


def kill_fl():
    subprocess.run(["pkill", "-x", FL_PROC], capture_output=True)


HANG_GRACE = 60    # seconds of finished-output stability before we declare FL hung
LOAD_GRACE = 20    # seconds to let a project load before judging it stalled
STALL_WINDOW = 20  # seconds of continuous idle CPU (no output) => blocked on a dialog
STALL_CPU = 40.0   # CPU% below this counts as "idle". An actual render pegs the
                   # CPU (90-195% observed); an FL stuck on a modal load dialog
                   # sits anywhere from ~5% to ~15%. 40% cleanly separates them.


def split_stems(flp, fmt):
    """Per-mixer-track stem files FL writes when 'Split mixer tracks' is on."""
    return sorted(flp.parent.glob(f"{glob.escape(flp.stem)}_*." + fmt))


def fresh_output(flp, fmt, since):
    """Return the primary output path if a fresh render exists, else None.

    Handles both normal single-file renders (<name>.<ext>) and projects that
    have 'Split mixer tracks' enabled, which instead produce per-insert stems
    plus <name>_Master.<ext> (the full mixdown) and <name>_Current.<ext>.
    """
    single = flp.with_suffix("." + fmt)
    if single.exists() and single.stat().st_mtime >= since:
        return single
    master = flp.parent / f"{flp.stem}_Master.{fmt}"
    if master.exists() and master.stat().st_mtime >= since:
        return master
    return None


def fl_render_pass(flp, fmt, timeout, hidden):
    """One FL launch rendering one format. Returns (status, message).

    status is one of:
      "ok"      - rendered fine
      "blocked" - FL stalled at load on a modal dialog (missing plugin/sample);
                  killed and should be skipped, not retried
      "error"   - some other failure (timeout, no output)

    FL 2024 on macOS hangs (never exits) after multi-format renders, so the
    tool only ever asks it for one format per launch. We watch for output:
    once a fresh output file exists and has stopped growing for HANG_GRACE
    seconds while FL is still alive, the render is done and FL gets killed.
    A project that never produces output while FL sits idle (low CPU) is stuck
    on a load dialog — detected via STALL_WINDOW and skipped fast.
    """
    # FL Studio's CLI parser breaks on paths containing spaces, so the project
    # is reached through a space-free symlink to its real parent directory.
    with tempfile.TemporaryDirectory(prefix="flprender_", dir="/tmp") as td:
        link = Path(td) / "proj"
        link.symlink_to(flp.parent)
        safe_flp = link / flp.name

        if hidden:
            cmd = ["open", "-Wgj", "-a", FL_APP, "--args",
                   "-R", str(safe_flp), "-E" + fmt]
        else:
            cmd = [f"{FL_APP}/Contents/MacOS/{FL_PROC}",
                   "-R", str(safe_flp), "-E" + fmt]

        start = time.time()
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        idle_since = None  # when FL first went idle with no output yet
        while True:
            if proc.poll() is not None:
                break
            now = time.time()
            out = fresh_output(flp, fmt, start)
            # live heartbeat so a long render never looks frozen
            if sys.stdout.isatty():
                state = "writing" if out else "rendering"
                sys.stdout.write(f"\r      {state} {fmt}… {int(now - start)}s ")
                sys.stdout.flush()
            # stall detection: no output + FL idle for a sustained window means
            # it's blocked on a load dialog (missing plugin/sample) — skip fast
            if not out and now - start > LOAD_GRACE:
                if fl_cpu() < STALL_CPU:
                    if idle_since is None:
                        idle_since = now
                    elif now - idle_since > STALL_WINDOW:
                        kill_fl()
                        proc.wait(timeout=15)
                        return "blocked", "blocked at load (missing plugin/sample)"
                else:
                    idle_since = None
            if now - start > timeout:
                idle = fl_cpu() < STALL_CPU
                kill_fl()
                proc.wait(timeout=15)
                if out:
                    return "error", f"timed out after {timeout}s (partial {fmt} left on disk)"
                if idle:
                    return "blocked", "blocked at load (missing plugin/sample)"
                return "error", f"timed out after {timeout}s while still busy"
            # hang rescue: output finished a while ago but FL won't exit
            if out and now - out.stat().st_mtime > HANG_GRACE:
                kill_fl()
                proc.wait(timeout=15)
                return "ok", "rendered (FL hung after finishing and was killed)"
            time.sleep(2)

    if fresh_output(flp, fmt, start):
        return "ok", "rendered"
    return "error", f"FL exited but produced no {fmt} file"


def normalize_output(flp, fmt, keep_stems):
    """Collapse a 'Split mixer tracks' render down to one <name>.<ext> file.

    Renames <name>_Master.<ext> to <name>.<ext> and removes the per-insert
    stems (unless keep_stems, which tucks them into a <name>_stems/ folder).
    No-op for normal single-file renders. Returns a short note or "".
    """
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
    """Render one project to all requested formats. Returns (status, seconds, message)."""
    start = time.time()
    fl_formats = list(formats)
    # mp3 is derived from the wav with lame (seconds) instead of a second
    # full FL render pass (minutes)
    lame = shutil.which("lame")
    mp3_via_lame = lame and "mp3" in fl_formats and "wav" in fl_formats
    if mp3_via_lame:
        fl_formats.remove("mp3")

    notes = []
    for fmt in fl_formats:
        status, msg = fl_render_pass(flp, fmt, timeout, hidden)
        if status != "ok":
            return status, time.time() - start, f"{fmt}: {msg}"
        if msg != "rendered":
            notes.append(msg)
        note = normalize_output(flp, fmt, keep_stems)
        if note:
            notes.append(note)
        time.sleep(1)  # let the app fully tear down between launches

    if mp3_via_lame:
        r = subprocess.run([lame, "--silent", "-V2",
                            str(flp.with_suffix(".wav")),
                            str(flp.with_suffix(".mp3"))],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return "error", time.time() - start, f"lame failed: {r.stderr.strip()[:200]}"

    return "ok", time.time() - start, "; ".join(notes) or "ok"


SKIP_FILE = "skipped.txt"  # absolute .flp paths to skip, one per line, in dest


def read_skiplist(dest):
    f = dest / SKIP_FILE
    if not f.exists():
        return set()
    return {line.strip() for line in f.read_text().splitlines() if line.strip()}


def write_skiplist(dest, paths):
    (dest / SKIP_FILE).write_text("\n".join(sorted(paths)) + "\n" if paths else "")


def dest_basenames(projects):
    """Map each project to a unique output basename (no extension).

    Normally just the flp stem; when several projects share a stem, the
    project's folder name is prefixed so files can coexist in one dest dir.
    """
    by_stem = {}
    for flp in projects:
        by_stem.setdefault(flp.stem, []).append(flp)
    names = {}
    for stem, flps in by_stem.items():
        if len(flps) == 1:
            names[flps[0]] = stem
        else:
            for flp in flps:
                names[flp] = f"{flp.parent.name}__{stem}"
    return names


PLAYER_HTML = """<!doctype html>
<meta charset="utf-8">
<title>flprender player</title>
<style>
  body { font-family: -apple-system, sans-serif; max-width: 720px; margin: 2rem auto; padding: 0 1rem; background:#fff; color:#111; }
  body[data-cols="2"] { max-width: 1150px; }
  body[data-cols="3"] { max-width: 1600px; }
  h1 { font-size: 1.2rem; } .muted { color:#777; font-size:.85rem; }
  header { display:flex; align-items:baseline; justify-content:space-between; gap:1rem; }
  #cols { border:1px solid #ccc; border-radius:4px; background:#fff; color:#555;
          font-size:.8rem; padding:.2rem .3rem; cursor:pointer; }
  #list { display:grid; grid-template-columns:repeat(var(--cols,1), 1fr);
          column-gap:1.5rem; }
  .row { padding:.6rem 0; border-bottom:1px solid #e2e2e2; min-width:0; }
  .row .name { margin-bottom:.3rem; word-break:break-all; }
  .new { color:#1a8f1a; font-size:.75rem; margin-left:.5rem; }
  .star, .dis { border:none; background:none; cursor:pointer; font-size:1.05rem;
          padding:0 .35rem 0 0; color:#bbb; vertical-align:-1px; }
  .star.on { color:#e6a800; }
  .dis { font-size:.95rem; filter:grayscale(1); opacity:.45; }
  .dis.on { filter:none; opacity:1; }
  audio { width:100%; height:32px; }
</style>
<header>
  <h1>flprender <span class="muted">— ★ favorites on top, then newest first (auto-refreshes)</span></h1>
  <select id="cols">
    <option value="1">1 column</option>
    <option value="2">2 columns</option>
    <option value="3">3 columns</option>
  </select>
</header>
<div id="list"></div>
<script>
let known = new Set(), first = true;

function setCols(n) {
  document.body.dataset.cols = n;
  document.documentElement.style.setProperty('--cols', n);
  localStorage.setItem('cols', n);
  document.getElementById('cols').value = n;
}
document.getElementById('cols').onchange = e => setCols(e.target.value);
setCols(localStorage.getItem('cols') || 1);

function makeRow(f) {
  const div = document.createElement('div');
  div.className = 'row';
  const star = document.createElement('button');
  star.className = 'star';
  star.title = 'favorite (pins to top on next page load)';
  const dis = document.createElement('button');
  dis.className = 'dis';
  dis.textContent = '\\u{1F44E}';
  dis.title = 'mark to delete (pins below favorites on next page load)';
  const apply = (state) => {
    star.textContent = state.fav ? '\\u2605' : '\\u2606';
    star.classList.toggle('on', state.fav);
    dis.classList.toggle('on', state.dislike);
  };
  apply(f);
  const toggle = (endpoint) => async () => {
    try {
      apply(await (await fetch(endpoint + '?name=' + encodeURIComponent(f.name),
                               {method: 'POST'})).json());
    } catch (e) {}
  };
  star.onclick = toggle('/fav');
  dis.onclick = toggle('/dislike');
  const name = document.createElement('div');
  name.className = 'name';
  name.append(star, dis, f.name);
  if (!first) name.insertAdjacentHTML('beforeend', '<span class="new">NEW</span>');
  name.insertAdjacentHTML('beforeend', ` <span class="muted">rendered ${f.time}</span>`);
  const audio = document.createElement('audio');
  audio.controls = true; audio.preload = 'none';
  audio.src = '/f/' + encodeURIComponent(f.name);
  div.append(name, audio);
  return div;
}

let pinned = 0;  // rows in the favorites+dislikes block at the top

async function refresh() {
  try {
    const files = await (await fetch('/list')).json();  // oldest -> newest
    const list = document.getElementById('list');
    if (first) {
      // one continuous grid: favorites, then dislikes, then the rest —
      // newest first within each group, flowing without line breaks
      const favs = [], dis = [], rest = [];
      for (const f of files) {
        known.add(f.name);
        (f.fav ? favs : f.dislike ? dis : rest).push(f);
      }
      for (const group of [favs, dis, rest])
        for (const f of group.reverse()) list.append(makeRow(f));
      pinned = favs.length + dis.length;
      first = false;
    } else {
      // new renders slot in right below the pinned block, newest on top
      // (marks toggled mid-session don't move rows, so playback survives)
      for (const f of files) {
        if (known.has(f.name)) continue;
        known.add(f.name);
        list.insertBefore(makeRow(f), list.children[pinned] || null);
      }
    }
  } catch (e) {}
  setTimeout(refresh, 3000);
}
refresh();
</script>
"""


class PlayerHandler(http.server.SimpleHTTPRequestHandler):
    dest = None  # set by start_player
    AUDIO_EXTS = (".mp3", ".wav", ".flac", ".ogg")
    FAV_FILE = "favorites.txt"   # one filename per line, lives in dest
    DIS_FILE = "dislikes.txt"    # tracks marked for deletion, same format
    marks_lock = threading.Lock()

    def log_message(self, *a):  # keep the render progress output clean
        pass

    def read_marks(self, fname):
        f = Path(self.dest) / fname
        if not f.exists():
            return set()
        return {line.strip() for line in f.read_text().splitlines() if line.strip()}

    def write_marks(self, fname, marks):
        (Path(self.dest) / fname).write_text(
            "\n".join(sorted(marks)) + "\n" if marks else "")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path not in ("/fav", "/dislike"):
            self.send_error(404)
            return
        name = urllib.parse.parse_qs(parsed.query).get("name", [""])[0]
        if not name or "/" in name:
            self.send_error(400)
            return
        # a track can be starred or disliked, never both — setting one clears
        # the other
        with self.marks_lock:
            favs = self.read_marks(self.FAV_FILE)
            dis = self.read_marks(self.DIS_FILE)
            if parsed.path == "/fav":
                if name in favs:
                    favs.discard(name)
                else:
                    favs.add(name)
                    dis.discard(name)
            else:
                if name in dis:
                    dis.discard(name)
                else:
                    dis.add(name)
                    favs.discard(name)
            self.write_marks(self.FAV_FILE, favs)
            self.write_marks(self.DIS_FILE, dis)
        body = json.dumps({"fav": name in favs, "dislike": name in dis}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            body = PLAYER_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/list":
            favs = self.read_marks(self.FAV_FILE)
            dis = self.read_marks(self.DIS_FILE)
            files = []
            for p in sorted(Path(self.dest).iterdir()):
                if p.suffix.lower() in self.AUDIO_EXTS and p.is_file():
                    st = p.stat()
                    files.append({"name": p.name, "mtime": st.st_mtime,
                                  "fav": p.name in favs,
                                  "dislike": p.name in dis,
                                  "time": time.strftime("%b %-d, %Y, %-I:%M %p",
                                                        time.localtime(st.st_mtime))})
            files.sort(key=lambda f: f["mtime"])
            body = json.dumps(files).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path.startswith("/f/"):
            name = urllib.parse.unquote(path[3:])
            f = Path(self.dest) / name
            # only serve audio files directly inside dest
            if ("/" in name or not f.is_file()
                    or f.suffix.lower() not in self.AUDIO_EXTS):
                self.send_error(404)
                return
            self.serve_file(f)
        else:
            self.send_error(404)

    def serve_file(self, f):
        """Serve with Range support so <audio> can seek."""
        size = f.stat().st_size
        ctype = {"mp3": "audio/mpeg", "wav": "audio/wav",
                 "flac": "audio/flac", "ogg": "audio/ogg"}[f.suffix.lstrip(".").lower()]
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            try:
                s, _, e = rng[6:].partition("-")
                start = int(s) if s else max(0, size - int(e))
                if s and e:
                    end = min(int(e), size - 1)
            except ValueError:
                pass
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        length = end - start + 1
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                remaining -= len(chunk)


def start_player(dest, port):
    """Serve the dest folder's audio on localhost. Returns the URL (or None)."""
    PlayerHandler.dest = str(dest)
    for p in range(port, port + 10):  # tolerate a busy port
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", p), PlayerHandler)
        except OSError:
            continue
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://localhost:{p}/"
    return None


MODE_MENU = """\
How should these projects be rendered?

  [1] Headless (fast, lower quality)
      FL runs hidden and renders every project automatically, one at a time.
      Uses FL's command-line render, which CANNOT enable "HQ for all plugins",
      so some projects will have mild aliasing/crackle. Great for cataloging
      which project sounds like what. No clicking required.

  [2] GUI (full quality, assisted)
      FL opens each project on screen so it can export at full quality with
      "HQ for all plugins" on (matches a normal manual export). You click
      File -> Export for each one; the tool manages the queue, skips finished
      ones, collapses split-mixer stems, and moves to the next automatically
      when it detects the file. Slower and needs you at the machine.

Choose 1 or 2: """


DEFAULT_ROOT = str(Path.home() / "Desktop" / "FL Studio Projects")


def choose_roots():
    """Ask which folder (or .flp) to render when none was passed on the CLI."""
    if not sys.stdin.isatty():
        sys.exit("no folder given (and not an interactive terminal to ask). "
                 "Pass a folder or .flp path as an argument.")
    default = DEFAULT_ROOT if Path(DEFAULT_ROOT).exists() else ""
    suffix = f"\n[{default}]: " if default else ": "
    while True:
        ans = input("Which folder (or .flp file) should I render?" + suffix).strip()
        # allow ~ and surrounding quotes pasted from Finder
        ans = os.path.expanduser(ans.strip('"').strip("'")) or default
        if ans and Path(ans).exists():
            return [ans]
        print(f"  '{ans}' not found — try again.\n")


DEFAULT_DEST = str(Path.home() / "Desktop" / "rendered_beats")


def choose_dest():
    """Ask where rendered files should be collected when --dest wasn't given."""
    if not sys.stdin.isatty():
        sys.exit("no destination folder given (and not an interactive terminal "
                 "to ask). Pass --dest DIR.")
    while True:
        ans = input(f"Where should the rendered files go?\n[{DEFAULT_DEST}]: ").strip()
        ans = os.path.expanduser(ans.strip('"').strip("'")) or DEFAULT_DEST
        parent = Path(ans).parent
        if parent.exists():
            return ans
        print(f"  parent folder '{parent}' doesn't exist — try again.\n")


def choose_mode():
    if not sys.stdin.isatty():
        print("(non-interactive: defaulting to headless mode)")
        return "headless"
    while True:
        choice = input(MODE_MENU).strip()
        if choice == "1":
            return "headless"
        if choice == "2":
            return "gui"
        print("  please type 1 or 2.\n")


def gui_export(flp, formats, keep_stems, poll_timeout):
    """Open a project in FL for a full-quality manual export; wait for output.

    The user does the actual File -> Export (keeping 'HQ for all plugins' on);
    the tool opens the project, waits for the output file(s) to appear, then
    normalizes split-mixer output and moves on. Press Enter to skip a project.
    Returns (ok, message).
    """
    with tempfile.TemporaryDirectory(prefix="flprender_", dir="/tmp") as td:
        link = Path(td) / "proj"
        link.symlink_to(flp.parent)
        safe_flp = link / flp.name

        start = time.time()
        subprocess.run(["open", "-a", FL_APP, str(safe_flp)],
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
                kill_fl()
                return "error", f"no export detected within {poll_timeout}s"
            # let the user skip without killing the whole run
            if select.select([sys.stdin], [], [], 2)[0]:
                sys.stdin.readline()
                kill_fl()
                return "skipped", "skipped by user"

    notes = []
    for f in formats:
        note = normalize_output(flp, f, keep_stems)
        if note:
            notes.append(note)
    kill_fl()  # close FL before the next project so there's no save prompt
    time.sleep(2)
    return "ok", "; ".join(notes) or "exported"


def main():
    ap = argparse.ArgumentParser(description="Batch-render .flp projects with FL Studio.")
    ap.add_argument("roots", nargs="*",
                    help="folder(s) or .flp file(s) to render; if omitted, you'll be asked")
    ap.add_argument("--format", default="mp3",
                    help="output format(s), comma-separated: mp3 (default), wav, flac, ogg (e.g. wav,mp3)")
    ap.add_argument("--limit", type=int, metavar="N", help="render at most N projects")
    ap.add_argument("--retries", type=int, default=1,
                    help="retry a failed project this many times (default 1); "
                         "FL crashes/hangs are often transient")
    ap.add_argument("--timeout", type=int, default=300,
                    help="per-project hard timeout in seconds (default 300); a backstop "
                         "for genuine hangs — real renders finish in well under 3 min")
    ap.add_argument("--dry-run", action="store_true", help="list what would be rendered, don't render")
    ap.add_argument("--check", action="store_true",
                    help="scan projects for missing samples and report; don't render")
    ap.add_argument("--render-anyway", action="store_true",
                    help="render projects with missing samples too (those sounds will be absent)")
    ap.add_argument("--retry-skipped", action="store_true",
                    help="re-attempt projects listed in skipped.txt (entries that "
                         "then render fine are removed from the list)")
    ap.add_argument("--force", action="store_true", help="re-render even if output is up to date")
    ap.add_argument("--include-backups", action="store_true", help="include Backup/autosave/overwritten .flp files")
    ap.add_argument("--dest", metavar="DIR",
                    help="destination folder where all rendered files go (asked if omitted)")
    ap.add_argument("--port", type=int, default=8765,
                    help="port for the localhost player page (default 8765)")
    ap.add_argument("--serve", action="store_true",
                    help="just serve the dest folder's player page; don't render")
    ap.add_argument("--keep-stems", action="store_true",
                    help="for 'Split mixer tracks' projects, keep the per-insert "
                         "stems in a <name>_stems/ folder instead of deleting them")
    ap.add_argument("--fl-app", metavar="APP",
                    help="FL Studio version to render with — a name like "
                         "'FL Studio 21' or a full .app path (default: newest installed)")
    ap.add_argument("--visible", action="store_true", help="let the FL window show (debugging)")
    ap.add_argument("--mode", choices=["ask", "headless", "gui"], default="ask",
                    help="headless = fast/lower quality automated render; "
                         "gui = full-quality assisted export; ask = prompt (default)")
    args = ap.parse_args()

    formats = [f.strip() for f in args.format.split(",") if f.strip()]
    bad = [f for f in formats if f not in ("wav", "mp3", "flac", "ogg")]
    if bad or not formats:
        sys.exit(f"error: invalid format(s): {', '.join(bad) or '(none)'}")

    global FL_APP
    if args.fl_app:
        cand = args.fl_app if args.fl_app.endswith(".app") else args.fl_app + ".app"
        if not cand.startswith("/"):
            cand = "/Applications/" + cand
        if not Path(cand).exists():
            installed = ", ".join(Path(a).stem for a in installed_fl_apps()) or "none"
            sys.exit(f"error: {cand} not found (installed: {installed})")
        FL_APP = cand

    if not Path(FL_APP).exists():
        sys.exit(f"error: no FL Studio installation found in /Applications")
    print(f"rendering with {Path(FL_APP).stem}")

    if args.serve:
        dest = Path(args.dest or choose_dest())
        if not dest.is_dir():
            sys.exit(f"error: {dest} is not a folder")
        url = start_player(dest, args.port)
        print(f"player running at {url}  (Ctrl+C to quit)")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
        return

    roots = args.roots or choose_roots()
    projects = list(find_projects(roots, args.include_backups))
    if not projects:
        sys.exit("no .flp files found")

    dest = Path(args.dest or choose_dest())
    dest.mkdir(parents=True, exist_ok=True)
    names = dest_basenames(projects)

    def dest_paths(flp):
        return [dest / f"{names[flp]}.{f}" for f in formats]

    todo, skipped = [], 0
    for flp in projects:
        outs = dest_paths(flp)
        if not args.force and all(o.exists() and o.stat().st_mtime >= flp.stat().st_mtime for o in outs):
            skipped += 1
        else:
            todo.append(flp)

    if args.limit is not None:
        todo = todo[:args.limit]

    print(f"{len(projects)} projects found, {skipped} already rendered, {len(todo)} to render\n")
    if args.dry_run:
        for flp in todo:
            print(f"  {flp}")
        return

    if not todo:
        return

    # pre-scan: parse each .flp and check its referenced sample files exist
    sample_issues = {}  # flp -> list of missing sample paths
    scan_targets = projects if args.check else todo
    print(f"pre-scanning {len(scan_targets)} projects for missing samples ... ",
          end="", flush=True)
    for flp in scan_targets:
        miss = missing_samples(flp)
        if miss:
            sample_issues[flp] = miss
    print(f"{len(sample_issues)} with missing samples")
    print("note: the pre-scan only sees audio files loaded into sampler/audio-clip\n"
          "channels (.wav/.mp3/...). Content that lives inside a plugin — FLEX\n"
          "packs, VST preset banks, Kontakt libraries — can't be checked, so a\n"
          "project can pass the scan and still be missing sounds at render time.\n")

    if args.check:
        for flp, miss in sample_issues.items():
            print(f"{flp}")
            for p in miss:
                print(f"    missing: {p}")
        if not sample_issues:
            print("all sample references resolve — no problems found")
        return

    skiplist = read_skiplist(dest)

    if sample_issues and not args.render_anyway:
        print(f"skipping {len(sample_issues)} projects with missing samples "
              "(render them anyway with --render-anyway):")
        for flp in sample_issues:
            print(f"  {flp.name}")
            skiplist.add(str(flp))
        print()
        write_skiplist(dest, skiplist)
        todo = [f for f in todo if f not in sample_issues]

    # skipped.txt in dest remembers projects that previously had to be skipped
    # (missing samples, load stalls) so they aren't re-attempted every run
    if args.retry_skipped:
        prior = [f for f in todo if str(f) in skiplist]
        if prior:
            print(f"retrying {len(prior)} projects from skipped.txt\n")
    else:
        prior = [f for f in todo if str(f) in skiplist]
        if prior:
            print(f"skipping {len(prior)} projects listed in {dest / SKIP_FILE}")
            print("(retry them with --retry-skipped, or edit that file)\n")
            todo = [f for f in todo if str(f) not in skiplist]

    if not todo:
        print("nothing left to render")
        return

    mode = args.mode if args.mode != "ask" else choose_mode()

    if fl_running():
        sys.exit("FL Studio is currently running — close it first so the batch "
                 "renderer doesn't fight with your session.")

    url = start_player(dest, args.port)
    if url:
        print(f"🎧 player: {url}  (open in your browser — new renders appear "
              "automatically)\n")

    rendered = 0
    blocked = []    # skipped: missing plugin/sample (blocked at load)
    user_skipped = []
    failures = []
    for i, flp in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {flp.name} ... ", end="", flush=True)
        if mode == "gui":
            status, msg = gui_export(flp, formats, args.keep_stems, args.timeout)
            secs = 0
        else:
            for attempt in range(1 + args.retries):
                if attempt:
                    print(f"retry {attempt} ... ", end="", flush=True)
                    time.sleep(3)
                status, secs, msg = render(flp, formats, args.timeout,
                                           hidden=not args.visible, keep_stems=args.keep_stems)
                # "blocked" is deterministic (missing plugin/sample) — don't retry
                if status in ("ok", "blocked"):
                    break

        if status == "ok":
            rendered += 1
            extra = f" [{msg}]" if msg and msg not in ("ok", "exported") else ""
            timing = f" in {secs:.0f}s" if secs else ""
            print(f"done{timing}{extra}")
            # FL writes next to the project; move into the central dest folder
            for src, out in zip(output_paths(flp, formats), dest_paths(flp)):
                if src.exists():
                    shutil.move(str(src), str(out))
            if str(flp) in skiplist:  # rendered fine after all — unlist it
                skiplist.discard(str(flp))
                write_skiplist(dest, skiplist)
        elif status == "blocked":
            print(f"SKIPPED — {msg}")
            blocked.append((flp, msg))
            skiplist.add(str(flp))
            write_skiplist(dest, skiplist)
        elif status == "skipped":
            print("skipped")
            user_skipped.append(flp)
        else:
            print(f"FAILED ({msg})")
            failures.append((flp, msg))
        time.sleep(1)  # let the app fully tear down between launches

    print(f"\nrendered {rendered}/{len(todo)}")
    if sample_issues and not args.render_anyway:
        print(f"\nskipped — missing samples, found by pre-scan ({len(sample_issues)}):")
        for flp, miss in sample_issues.items():
            print(f"  {flp}")
            for p in miss:
                print(f"      missing: {p}")
    if blocked:
        print(f"\nskipped — stalled at load, likely missing plugin ({len(blocked)}):")
        for flp, _ in blocked:
            print(f"  {flp}")
    if user_skipped:
        print(f"\nskipped by you ({len(user_skipped)}):")
        for flp in user_skipped:
            print(f"  {flp}")
    if failures:
        print(f"\nfailures ({len(failures)}):")
        for flp, msg in failures:
            print(f"  {flp}\n    -> {msg}")

    if url:
        print(f"\n🎧 player still running at {url} — Ctrl+C to quit")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
