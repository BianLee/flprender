"""Project discovery, output naming, and persistent state files."""

import json
from pathlib import Path

BACKUP_MARKERS = ("autosaved at", "overwritten at")
SKIP_FILE = "skipped.txt"
SOURCES_FILE = "sources.json"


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
    (dest / SOURCES_FILE).write_text(json.dumps(sources, indent=1, sort_keys=True))


def find_projects(roots, include_backups):
    seen = set()
    for root in roots:
        p = Path(root)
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


def dest_basenames(projects):
    """Unique output basename per project; folder-prefixed when stems collide."""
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


def read_skiplist(dest):
    f = dest / SKIP_FILE
    if not f.exists():
        return set()
    return {line.strip() for line in f.read_text().splitlines() if line.strip()}


def write_skiplist(dest, paths):
    (dest / SKIP_FILE).write_text("\n".join(sorted(paths)) + "\n" if paths else "")
