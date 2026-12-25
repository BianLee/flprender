#!/usr/bin/env python3
"""flprender — batch-render FL Studio (.flp) projects to audio on macOS.

Run bare and it asks for everything: which folder to scan, where rendered
files go, and headless vs assisted mode. See README.md.
"""

import argparse
import os
import signal
import sys
import time
from pathlib import Path

import autoexport
import flstudio
from flp_parse import missing_samples
from library import (AUDIO_EXTS, SKIP_FILE, dest_basenames, find_projects,
                     locked_sources, read_skiplist, read_sources, write_skiplist)
from player import start_player
from rendering import gui_export, render

DEFAULT_ROOT = str(Path.home() / "Desktop" / "FL Studio Projects")
DEFAULT_DEST = str(Path.home() / "Desktop" / "rendered_tracks")

MODE_MENU = """\
How should these projects be rendered?

  [1] Headless (fast, lower quality)
      FL runs hidden and renders every project automatically, one at a time.
      Uses FL's command-line render, which CANNOT enable "HQ for all plugins",
      so some projects will have mild aliasing/crackle. Great for cataloging
      which project sounds like what. No clicking required.

  [2] Automatic full quality
      FL opens each project on screen and this tool presses the Export buttons
      for you, with "HQ for all plugins" on. mp3 and wav only. Don't use the
      Mac meanwhile: FL has to stay in front. macOS asks once for permission.

  [3] GUI (full quality, assisted)
      FL opens each project on screen so it can export at full quality with
      "HQ for all plugins" on (matches a normal manual export). You click
      File -> Export for each one; the tool manages the queue, skips finished
      ones, collapses split-mixer stems, and moves to the next automatically
      when it detects the file. Slower and needs you at the machine.

Choose 1, 2 or 3: """

PRESCAN_NOTE = """\
note: the pre-scan only sees audio files loaded into sampler/audio-clip
channels (.wav/.mp3/...). Content that lives inside a plugin — FLEX
packs, VST preset banks, Kontakt libraries — can't be checked, so a
project can pass the scan and still be missing sounds at render time.
"""


def choose_roots():
    if not sys.stdin.isatty():
        sys.exit("no folder given (and not an interactive terminal to ask). "
                 "Pass a folder or .flp path as an argument.")
    default = DEFAULT_ROOT if Path(DEFAULT_ROOT).exists() else ""
    suffix = f"\n[{default}]: " if default else ": "
    while True:
        ans = input("Which folder (or .flp file) should I render?" + suffix).strip()
        ans = os.path.expanduser(ans.strip('"').strip("'")) or default
        if ans and Path(ans).exists():
            return [ans]
        print(f"  '{ans}' not found — try again.\n")


def choose_dest():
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
            return "auto"
        if choice == "3":
            return "gui"
        print("  please type 1, 2 or 3.\n")


def parse_args():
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
    ap.add_argument("--mode", choices=["ask", "headless", "auto", "gui"], default="ask",
                    help="headless = fast/lower quality automated render; "
                         "auto = full quality, pressing FL's Export buttons for you; "
                         "gui = full-quality assisted export; ask = prompt (default)")
    return ap.parse_args()


def resolve_fl_app(name):
    cand = name if name.endswith(".app") else name + ".app"
    if not cand.startswith("/"):
        cand = "/Applications/" + cand
    if not Path(cand).exists():
        installed = ", ".join(Path(a).stem for a in flstudio.installed_apps()) or "none"
        sys.exit(f"error: {cand} not found (installed: {installed})")
    flstudio.set_app_path(cand)


def serve_only(args):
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


def prescan(projects):
    """Missing samples per affected project."""
    print(f"pre-scanning {len(projects)} projects for missing samples ... ",
          end="", flush=True)
    issues, unreadable = {}, []
    for flp in projects:
        miss = missing_samples(flp)
        if miss is None:
            unreadable.append(flp)
        elif miss:
            issues[flp] = miss
    print(f"{len(issues)} with missing samples")
    if unreadable:
        print(f"could not check {len(unreadable)} (damaged or unsupported .flp):")
        for flp in unreadable:
            print(f"  {flp}")
    print(PRESCAN_NOTE)
    return issues, unreadable


def check_only(args):
    projects = list(find_projects(args.roots or choose_roots(), args.include_backups))
    if not projects:
        sys.exit("no .flp files found")
    issues, unreadable = prescan(projects)
    for flp, miss in issues.items():
        print(f"{flp}")
        for p in miss:
            print(f"    missing: {p}")
    if not issues and not unreadable:
        print("all sample references resolve — no problems found")


def main():
    args = parse_args()

    formats = [f.strip() for f in args.format.split(",") if f.strip()]
    bad = [f for f in formats if f not in ("wav", "mp3", "flac", "ogg")]
    if bad or not formats:
        sys.exit(f"error: invalid format(s): {', '.join(bad) or '(none)'}")

    if args.serve:
        serve_only(args)
        return

    if args.fl_app:
        resolve_fl_app(args.fl_app)

    if args.check:
        check_only(args)
        return

    if not Path(flstudio.app_path).exists():
        sys.exit("error: no FL Studio installation found in /Applications")
    print(f"rendering with {Path(flstudio.app_path).stem}")

    roots = args.roots or choose_roots()
    projects = list(find_projects(roots, args.include_backups))
    if not projects:
        sys.exit("no .flp files found")

    dest = Path(args.dest or choose_dest())
    dest.mkdir(parents=True, exist_ok=True)
    sources = read_sources(dest)
    names = dest_basenames(projects, sources)

    rendered_index = {}
    for p in dest.rglob("*"):
        if p.suffix.lower() in AUDIO_EXTS and p.is_file():
            m = p.stat().st_mtime
            if m > rendered_index.get(p.name, 0):
                rendered_index[p.name] = m

    todo, skipped, moved = [], 0, {}
    for flp in projects:
        outs = [f"{names[flp]}.{f}" for f in formats]
        if not args.force and all(rendered_index.get(o, 0) >= flp.stat().st_mtime for o in outs):
            skipped += 1
            moved.update((o, str(flp)) for o in outs
                         if o in sources and not Path(sources[o]).exists())
        else:
            todo.append(flp)

    print(f"{len(projects)} projects found, {skipped} already rendered, {len(todo)} to render\n")

    skiplist = read_skiplist(dest)
    prior = [f for f in todo if str(f) in skiplist]
    if prior and args.retry_skipped:
        print(f"retrying {len(prior)} projects from skipped.txt\n")
    elif prior:
        print(f"skipping {len(prior)} projects listed in {dest / SKIP_FILE}")
        print("(retry them with --retry-skipped, or edit that file)\n")
        todo = [f for f in todo if str(f) not in skiplist]

    if moved and not args.dry_run:
        with locked_sources(dest) as current:
            current.update(moved)

    if args.dry_run:
        for flp in todo[:args.limit]:
            print(f"  {flp}")
        return

    sample_issues = prescan(todo)[0] if todo else {}
    if sample_issues and not args.render_anyway:
        print(f"skipping {len(sample_issues)} projects with missing samples "
              "(render them anyway with --render-anyway):")
        for flp in sample_issues:
            print(f"  {flp.name}")
            skiplist.add(str(flp))
        print()
        write_skiplist(dest, skiplist)
        todo = [f for f in todo if f not in sample_issues]

    todo = todo[:args.limit]
    if not todo:
        print("nothing left to render")
        return

    mode = args.mode if args.mode != "ask" else choose_mode()

    if mode == "auto":
        unsupported = [f for f in formats if f not in autoexport.SHORTCUTS]
        if unsupported:
            sys.exit(f"error: automatic full quality can't export {', '.join(unsupported)}; "
                     "use wav or mp3, or --mode gui")

    if flstudio.is_running():
        sys.exit("FL Studio is currently running — close it first so the batch "
                 "renderer doesn't fight with your session.")

    if mode != "gui":
        problem = flstudio.input_problem()
        if not problem and mode == "auto":
            problem = autoexport.permission_problem()
        if problem:
            sys.exit(f"error: {problem}")

    # let a Stop from the app unwind normally, so staging folders are removed
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    url = start_player(dest, args.port)
    if url:
        print(f"🎧 player: {url}  (open in your browser — new renders appear "
              "automatically)\n")

    rendered = 0
    blocked = []
    unrecorded = []  # stalls not yet in skipped.txt; see below
    user_skipped = []
    failures = []
    suspects = []
    for i, flp in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {flp.name} ... ", end="", flush=True)
        outputs = {f: dest / f"{names[flp]}.{f}" for f in formats}
        if mode == "gui":
            status, msg = gui_export(flp, outputs, args.keep_stems, args.timeout)
            secs = 0
        else:
            for attempt in range(1 + args.retries):
                if attempt:
                    print(f"retry {attempt} ... ", end="", flush=True)
                    time.sleep(3)
                status, secs, msg = render(flp, outputs, args.timeout,
                                           hidden=not args.visible, keep_stems=args.keep_stems,
                                           accept_suspect=attempt == args.retries,
                                           full_quality=mode == "auto")
                if status != "error":
                    break

        if status in ("ok", "suspect") and flp.exists():
            with locked_sources(dest) as sources:
                for out in outputs.values():
                    sources[out.name] = str(flp)

        if status == "ok":
            rendered += 1
            extra = f" [{msg}]" if msg and msg not in ("ok", "exported") else ""
            timing = f" in {secs:.0f}s" if secs else ""
            print(f"done{timing}{extra}")
            if str(flp) in skiplist:
                skiplist.discard(str(flp))
                write_skiplist(dest, skiplist)
        elif status == "blocked":
            print(f"SKIPPED — {msg}")
            problem = flstudio.input_problem() if mode != "gui" else None
            if problem:
                print(f"\nstopping: {problem}")
                break
            blocked.append((flp, msg))
            unrecorded.append(str(flp))
            if not rendered and len(blocked) == 3:
                print("\nEvery project so far has stalled, so the cause is probably FL "
                      "itself, not these projects.\nOpen FL Studio by hand and check "
                      "for a message at startup.\n")
        elif status == "suspect":
            print(f"CHECK THIS ONE — {msg}")
            suspects.append((flp, msg))
        elif status == "skipped":
            print("skipped")
            user_skipped.append(flp)
        else:
            print(f"FAILED ({msg})")
            failures.append((flp, msg))

        # A stall counts against a project only once FL has rendered something,
        # so a problem with FL itself doesn't get good projects skipped forever.
        if rendered and unrecorded:
            skiplist.update(unrecorded)
            write_skiplist(dest, skiplist)
            unrecorded = []

    print(f"\nrendered {rendered}/{len(todo)}")
    if sample_issues and not args.render_anyway:
        print(f"\nskipped — missing samples, found by pre-scan ({len(sample_issues)}):")
        for flp, miss in sample_issues.items():
            print(f"  {flp}")
            for p in miss:
                print(f"      missing: {p}")
    if blocked:
        print(f"\nskipped — stalled at load, often a missing plugin ({len(blocked)}):")
        for flp, _ in blocked:
            print(f"  {flp}")
    if user_skipped:
        print(f"\nskipped by you ({len(user_skipped)}):")
        for flp in user_skipped:
            print(f"  {flp}")
    if suspects:
        print(f"\nFL crashed while rendering, listen before trusting ({len(suspects)}):")
        for flp, msg in suspects:
            print(f"  {flp}\n    -> {msg}")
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
