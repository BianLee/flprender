<h1 align="center">flprender</h1>
<p align="center">Batch-render every FL Studio project on your Mac to audio — then listen, star, and prune from a local web player</p>

<p align="center">
  <img src="./demoPic.png" alt="flprender demo" width="720" />
</p>

## Getting started (this is the normal way to use it)

Double-click **`FLP Render.app`** (or `Render Beats.command`, which opens it).
It's a native macOS app: pick your projects folder and output folder with
normal folder dialogs, choose format / FL version / render mode, hit
**Start Rendering**, and watch progress in the window. The web player starts
automatically — the **Open Player** button shows it in your browser.

To just listen to what's already rendered (no rendering), double-click
**`Open Player.command`** — it serves `~/Desktop/rendered_tracks` and opens
the player page.

First launch on a fresh Mac may show a security prompt (right-click → Open to
get past Gatekeeper).

## Requirements

- **macOS 13+** and **FL Studio** installed in `/Applications` (any recent
  version; the newest is used by default).
- **`python3`** — the app is a native Swift front-end, but the render engine
  is Python. macOS offers to install its developer tools automatically the
  first time if missing.
- **`lame`** (`brew install lame`) — only needed for mp3 output; wav/flac/ogg
  work without it.
- The prebuilt `FLP Render.app` binary is Intel (x86_64); Apple Silicon Macs
  run it via Rosetta, or rebuild it natively in one line:
  `swiftc -O -parse-as-library gui-swift/FLPRender.swift -o "FLP Render.app/Contents/MacOS/FLPRender"`
- The `.app` must stay in this folder — it drives `flprender.py` beside it.

## Render modes

When rendering, you choose one of three modes:

- **Headless** — FL runs hidden and renders every project automatically, one at
  a time, no clicking. Fast and unattended. Uses FL's command-line render, which
  **cannot** enable "HQ for all plugins", so some projects have mild
  aliasing/crackle. This is *preview/reference* quality — great for cataloging
  which project sounds like what.
- **Automatic full quality** (`--mode auto`) — FL opens each project on screen
  and the tool presses the Export buttons for you, with "HQ for all plugins" on.
  mp3 and wav only. It works on a temporary copy, and refuses to export if it
  can't confirm the HQ setting. FL must stay in front, so don't use the Mac
  meanwhile. macOS asks for Accessibility permission (and Automation, for System
  Events) for the app you start it from: FLP Render or your terminal. Rebuilding
  the app can make macOS ask again.
- **GUI (assisted)** — FL opens each project on screen so you can export at full
  quality with "HQ for all plugins" on (identical to a normal manual export).
  You click File → Export for each one; the tool manages the queue, skips
  finished projects, collapses split-mixer stems, and auto-advances when it sees
  the output file. Slower and needs you at the machine, but full quality.

> **Why not just headless?** FL's high-quality plugin rendering ("HQ for all plugins")
> is a toggle that only exists in the Export *dialog*. The command-line render
> has no dialog and no flag for it, so headless renders are inherently
> draft-quality. Matching a manual export requires driving the GUI. (Verified by
> A/B: unchecking "HQ for all plugins" in a manual export reproduces the exact
> crackle the headless render has.)

## FL Studio versions

The tool auto-detects every `FL Studio*.app` in `/Applications` and renders
with the **newest** one by default (year names like 2024/2025 and old numbers
like 20/21 both sort correctly). Pick a specific version with
`--fl-app "FL Studio 21"` (CLI) or the *FL version* dropdown (GUI app).

Note FL's own rule: an older FL can't open a project saved by a newer FL —
it stalls on a "made with a newer version" warning, which the tool detects and
skips. So only pick an older version for projects that were actually saved
with it; the newest-installed default is right for almost everyone.

## Command line (advanced)

Everything the app does is also available from the terminal:

```bash
# Ask for the mode, then render everything to mp3 (skips already-rendered)
python3 flprender.py ~/Desktop/"FL Studio Projects"

# Force a mode without the prompt
python3 flprender.py --mode headless ~/Desktop/"FL Studio Projects"
python3 flprender.py --mode auto ~/Desktop/"FL Studio Projects"
python3 flprender.py --mode gui ~/Desktop/"FL Studio Projects"

# See what would be rendered without doing it
python3 flprender.py --dry-run ~/Desktop/"FL Studio Projects"

# Scan all projects for missing samples (no rendering, ~1s)
python3 flprender.py --check ~/Desktop/"FL Studio Projects"

# WAV instead of mp3 (default is mp3)
python3 flprender.py --format wav ~/Desktop/"FL Studio Projects"

# Just one project, or the first N pending (quick test)
python3 flprender.py "~/Desktop/FL Studio Projects/2026/feb2/feb2.flp"
python3 flprender.py --limit 5 ~/Desktop/"FL Studio Projects"

# Skip the destination question too
python3 flprender.py --dest ~/Desktop/rendered_tracks ~/Desktop/"FL Studio Projects"
```

You can point it at a folder (scanned recursively) or a single `.flp` file.

## Web player (listen without rendering)

To just open the player page for your rendered files — no scanning, no FL
Studio, no rendering:

```bash
python3 ~/Desktop/flprender/flprender.py --serve --dest ~/Desktop/rendered_tracks
```

It prints the URL (usually `http://localhost:8765/`; add `--port N` to pick a
port). The page lists everything in the folder — ★ favorites first, then 👎
delete-marked tracks, then the rest newest first — with in-browser playback, a
1/2/3-column view menu, subfolder navigation (📁 rows + Up button), and
auto-refresh as new files land. Stars and dislikes persist to
`favorites.txt` / `dislikes.txt` per folder. Ctrl+C stops it.

Each track also maps back to the `.flp` that produced it (recorded in
`sources.json` at render time), so you can **manage projects from the player**:
🗑 deletes the track *and* its `.flp` (both go to the Trash, after a
confirmation), ✏️ renames both in one step. Listen, judge, prune.

During a render run this same player starts automatically, so you only need
this command when you want to browse or listen later.

## Behavior

- Default output is **mp3**. Everything is collected into the destination
  folder you choose, named after the project (`feb2.mp3`); when two projects
  share a name, the project's folder is prefixed (`jul4__beat.mp3`). A project
  keeps the name it was first rendered under, and never takes a name that
  belongs to a different project.
  Use `--format wav` (or `flac`, `ogg`) to change format.
- A project whose audio is already newer than its `.flp` is skipped, so
  re-running resumes where it left off. `--force` re-renders everything.
- **Split mixer tracks:** if a project has that export option saved, FL writes a
  stem per mixer insert (`_Insert 1`…, `_Current`, `_Master`). The tool keeps
  `_Master` (the full mixdown) as the single `song.mp3` and drops the stems.
  Pass `--keep-stems` to move them into a `song_stems/` folder instead.
- **Your project folders are left alone.** Headless mode renders a temporary
  copy of each `.flp` in a private folder under `/tmp`, so FL never overwrites
  an export you saved next to the project. In GUI mode you export next to the
  project yourself; the tool waits for the file to finish, then collects it.
- If FL crashes partway, the render is retried. If it crashes every time, the
  track is kept only when there is no earlier one, and listed at the end as
  one to check.
- FL's auto-backups (`Backup/` folders, "autosaved"/"overwritten" files) are
  skipped unless you pass `--include-backups`.
- Projects render one at a time. Headless mode gives each a 5-minute hard
  timeout (`--timeout`, default 300s) and one retry (`--retries`); FL is
  crash-prone, so failures are often transient. Real renders finish in well
  under 3 minutes — the timeout is just a backstop for a genuine hang. Most
  stuck projects are caught much sooner by the idle-stall detector (below).
- The tool refuses to start while FL Studio is already open, so it never fights
  a live session.
- Projects with an **empty playlist** (unused templates) render one bar of
  silence — that's FL, not a bug.

## Known gotchas

- **Missing samples — detected up front:** before rendering, every `.flp` is
  parsed directly (no FL needed, ~1s for hundreds of projects) and each
  referenced sample path is checked on disk. Projects with missing samples are
  **skipped and listed** with exactly which files are gone; render them anyway
  (with those sounds absent) via `--render-anyway`. Run `--check` to only scan
  and report without rendering. The count matches FL's own "N samples could
  not be located" dialog.
  **The pre-scan isn't perfect:** it only sees audio files loaded into
  sampler/audio-clip channels. Content referenced *inside* a plugin — FLEX
  packs (e.g. `Essential Guitars.flexpack`), VST preset banks, Kontakt
  libraries — is stored in opaque plugin state and can't be checked, so a
  project can pass the scan and still be missing sounds (or stall) at render
  time. The runtime stall detector is the safety net for those.
- **`skipped.txt` — persistent skip memory:** every project skipped for missing
  samples or a load stall is recorded (absolute `.flp` path, one per line) in
  `skipped.txt` in the destination folder, and checked before every render — so
  broken projects don't get re-attempted (and re-stalled on) run after run.
  To retry them after fixing samples/plugins: `--retry-skipped` (anything that
  then renders fine is removed from the list automatically), or just edit or
  delete the file.
- **Missing plugins / load stalls:** missing *plugins* can't be pre-scanned the
  same way. If FL stalls at load (idle CPU, no output for ~40s), the tool kills
  it and lists the project under "stalled at load, often a missing plugin".
  Stalls are remembered in `skipped.txt` only if something else rendered in the
  same run; if everything stalls, the problem is FL and not your projects.
  These aren't retried — the failure is deterministic. FL may briefly surface
  on screen for its dialog; there's no CLI flag to suppress that.
- **AirPods and other Bluetooth headsets:** if one is the Mac's microphone
  input, FL opens with a sample-rate warning and waits for a click, so hidden
  renders would all stall. The tool checks for this and tells you to pick
  another input in System Settings > Sound > Input.
- **Quality:** headless = draft quality (see the note above). Use automatic
  full quality or GUI mode for anything you need at full quality.

## Project layout

- `FLP Render.app` + `gui-swift/FLPRender.swift` — native macOS front-end
- `flprender.py` — CLI entry point and run orchestration
- `flprender_gui.py` — legacy tkinter front-end (same features, kept as a
  fallback)
- `flstudio.py` — FL installation discovery and process control
- `flp_parse.py` — binary `.flp` parsing / missing-sample detection
- `rendering.py` — render passes, stall & hang handling, stem cleanup
- `autoexport.py` + `fl_driver.js` — presses FL's Export buttons (automatic full
  quality)
- `library.py` — project discovery, output naming, skip list, source mapping
- `player.py` + `player.html` — the localhost web player

## Why projects are staged in /tmp

FL writes its output next to the project it opens, and its CLI argument parser
breaks on paths containing spaces (e.g. `FL Studio Projects`). So each headless
render opens a copy of the `.flp`, with a space-free name, in a temporary
folder. The project's neighbouring files are symlinked beside the copy, so
samples stored in the project folder still resolve.

## Tests

`python3 -m unittest discover tests` runs the suite. It uses a stand-in for FL
Studio, so FL doesn't need to be installed and is never launched.
