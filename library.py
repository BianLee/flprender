"""Project discovery, output naming, and persistent state files."""

import contextlib
import fcntl
import json
import os
import shutil
from pathlib import Path

AUDIO_EXTS = (".mp3", ".wav", ".flac", ".ogg")

BACKUP_MARKERS = ("autosaved at", "overwritten at")
SKIP_FILE = "skipped.txt"
SOURCES_FILE = "sources.json"
LOCK_FILE = ".flprender.lock"


def read_sources(dest):
    """Mapping of rendered filename -> absolute source .flp path."""
    f = dest / SOURCES_FILE
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text())
    except json.JSONDecodeError:
        return {}


def write_sources(dest, sources):
    tmp = dest / f".{SOURCES_FILE}.tmp"
    tmp.write_text(json.dumps(sources, indent=1, sort_keys=True))
    os.replace(tmp, dest / SOURCES_FILE)


@contextlib.contextmanager
def locked_sources(dest):
    """Read-modify-write sources.json; the player and a render run share it."""
    with open(dest / LOCK_FILE, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sources = read_sources(dest)
        before = dict(sources)
        yield sources
        if sources != before:
            write_sources(dest, sources)


def source_key(dest, audio, sources):
    """The sources.json key for a track, or None if its project isn't certain.

    Top-level tracks are keyed by name. A track in a subfolder is keyed by its
    relative path, or by bare name if it was moved there by hand, which only
    counts when no other track in the destination has the same name.
    """
    rel = audio.relative_to(dest).as_posix()
    if rel in sources:
        return rel
    if audio.name in sources:
        same_name = [p for p in dest.rglob("*") if p.name == audio.name and p.is_file()]
        if len(same_name) == 1:
            return audio.name
    return None


def trash(path):
    """Move a file to the user's Trash (recoverable, never destroyed)."""
    bin_dir = Path.home() / ".Trash"
    target = bin_dir / path.name
    n = 1
    while target.exists():
        target = bin_dir / f"{path.stem} {n}{path.suffix}"
        n += 1
    shutil.move(str(path), str(target))


def find_projects(roots, include_backups):
    seen = set()
    for root in roots:
        p = Path(os.path.abspath(os.path.expanduser(root)))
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


def dest_basenames(projects, sources=None):
    """Unique output basename per project.

    A project keeps the name it was rendered under before. New ones get their
    own name, folder-prefixed when several projects share it, and numbered if
    that is taken too. Names compare case-insensitively, like macOS paths.
    A project whose folder was moved also keeps its name: the recorded .flp is
    gone and this one has the same file and folder name.
    """
    names, owner, recorded = {}, {}, {}
    wanted = set(projects)
    for key, src in sorted((sources or {}).items()):
        base = Path(key).stem
        flp = Path(src)
        recorded.setdefault(base.lower(), base)
        if owner.setdefault(base.lower(), flp) == flp and flp in wanted:
            names.setdefault(flp, base)

    by_stem = {}
    for flp in projects:
        by_stem.setdefault(flp.stem.lower(), []).append(flp)
    for flp in projects:
        if flp in names:
            continue
        moved = [base for base, old in owner.items()
                 if (old.name, old.parent.name) == (flp.name, flp.parent.name)
                 and old not in wanted and not old.exists()]
        if len(moved) == 1:
            owner[moved[0]] = flp
            names[flp] = recorded[moved[0]]
            continue
        prefixed = f"{flp.parent.name}__{flp.stem}"
        name = flp.stem if len(by_stem[flp.stem.lower()]) == 1 else prefixed
        n = 2
        while owner.get(name.lower(), flp) != flp:
            if name == flp.stem:
                name = prefixed
            else:
                name = f"{prefixed} ({n})"
                n += 1
        owner[name.lower()] = flp
        names[flp] = name
    return names


def read_skiplist(dest):
    f = dest / SKIP_FILE
    if not f.exists():
        return set()
    return {line.strip() for line in f.read_text().splitlines() if line.strip()}


def write_skiplist(dest, paths):
    (dest / SKIP_FILE).write_text("\n".join(sorted(paths)) + "\n" if paths else "")
