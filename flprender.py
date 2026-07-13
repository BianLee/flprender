#!/usr/bin/env python3
"""flprender — batch-render FL Studio (.flp) projects to audio on macOS.

Run bare and it asks for everything: which folder to scan, where rendered
files go, and headless vs assisted mode. See README.md.
"""

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

import flstudio
from flp_parse import missing_samples
from library import (SKIP_FILE, dest_basenames, find_projects, output_paths,
                     read_skiplist, read_sources, write_skiplist, write_sources)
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

  [2] GUI (full quality, assisted)
      FL opens each project on screen so it can export at full quality with
      "HQ for all plugins" on (matches a normal manual export). You click
      File -> Export for each one; the tool manages the queue, skips finished
      ones, collapses split-mixer stems, and moves to the next automatically
      when it detects the file. Slower and needs you at the machine.

Choose 1 or 2: """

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
            return "gui"
        print("  please type 1 or 2.\n")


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
    ap.add_argument("--mode", choices=["ask", "headless", "gui"], default="ask",
                    help="headless = fast/lower quality automated render; "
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


def main():
    args = parse_args()

    formats = [f.strip() for f in args.format.split(",") if f.strip()]
    bad = [f for f in formats if f not in ("wav", "mp3", "flac", "ogg")]
    if bad or not formats:
        sys.exit(f"error: invalid format(s): {', '.join(bad) or '(none)'}")

    if args.fl_app:
        resolve_fl_app(args.fl_app)
    if not Path(flstudio.app_path).exists():
        sys.exit("error: no FL Studio installation found in /Applications")
    print(f"rendering with {Path(flstudio.app_path).stem}")

    if args.serve:
        serve_only(args)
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

    sources = read_sources(dest)
    for flp in projects:
        for f in formats:
            sources[f"{names[flp]}.{f}"] = str(flp)
    write_sources(dest, sources)

    rendered_index = {}
    for p in dest.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".flac", ".ogg"):
            m = p.stat().st_mtime
            if m > rendered_index.get(p.name, 0):
                rendered_index[p.name] = m

    todo, skipped = [], 0
    for flp in projects:
        outs = [f"{names[flp]}.{f}" for f in formats]
        if not args.force and all(rendered_index.get(o, 0) >= flp.stat().st_mtime for o in outs):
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

    sample_issues = {}
    scan_targets = projects if args.check else todo
    print(f"pre-scanning {len(scan_targets)} projects for missing samples ... ",
          end="", flush=True)
    for flp in scan_targets:
        miss = missing_samples(flp)
        if miss:
            sample_issues[flp] = miss
    print(f"{len(sample_issues)} with missing samples")
    print(PRESCAN_NOTE)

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

    if flstudio.is_running():
        sys.exit("FL Studio is currently running — close it first so the batch "
                 "renderer doesn't fight with your session.")

    url = start_player(dest, args.port)
    if url:
        print(f"🎧 player: {url}  (open in your browser — new renders appear "
              "automatically)\n")

    rendered = 0
    blocked = []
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
                if status in ("ok", "blocked"):
                    break

        if status == "ok":
            rendered += 1
            extra = f" [{msg}]" if msg and msg not in ("ok", "exported") else ""
            timing = f" in {secs:.0f}s" if secs else ""
            print(f"done{timing}{extra}")
            for src, out in zip(output_paths(flp, formats), dest_paths(flp)):
                if src.exists():
                    shutil.move(str(src), str(out))
            if str(flp) in skiplist:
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
        time.sleep(1)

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
