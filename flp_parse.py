"""Binary .flp parsing: event stream and missing-sample detection."""

import struct
from pathlib import Path

import flstudio

SAMPLE_PATH_EVENT = 196


def path_macros():
    return {"%FLStudioFactoryData%": flstudio.app_path + "/Contents/Resources/FL"}


def events(data):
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
        if pos > end:
            raise ValueError("truncated FLP file")
        yield eid, payload


def missing_samples(flp):
    """Referenced sample paths that don't exist on disk, or None if unparseable."""
    try:
        data = flp.read_bytes()
        missing, seen = [], set()
        macros = path_macros()
        for eid, payload in events(data):
            if eid != SAMPLE_PATH_EVENT:
                continue
            try:
                p = payload.decode("utf-16-le").rstrip("\x00")
            except UnicodeDecodeError:
                p = payload.decode("latin-1").rstrip("\x00")
            if not p or p in seen:
                continue
            seen.add(p)
            expanded = p
            for macro, root in macros.items():
                expanded = expanded.replace(macro, root)
            if expanded.startswith("%"):
                continue
            if not Path(expanded).exists():
                missing.append(p)
        return missing
    except Exception:
        return None
