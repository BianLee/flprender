"""A stand-in for FL Studio, shared by the tests."""

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import flstudio  # noqa: E402
import rendering  # noqa: E402

real_input_problem = flstudio.input_problem

SCRIPT = """#!/bin/sh
# usage: -R <project.flp> -E<format>
base="${2%.flp}"; fmt="${3#-E}"
echo "$2" >> "$FAKE_LOG"
case "$FAKE_MODE" in
  split) for s in "Insert 1" Current Master; do echo "$s" > "${base}_$s.$fmt"; done ;;
  crash) echo partial > "$base.$fmt"; exit 1 ;;
  crash_once)
    if [ -e "$FAKE_LOG.crashed" ]; then echo render > "$base.$fmt"
    else touch "$FAKE_LOG.crashed"; echo partial > "$base.$fmt"; exit 1; fi ;;
  nothing) ;;
  stubborn) trap '' TERM; while :; do sleep 0.2; done ;;
  *) echo render > "$base.$fmt" ;;
esac
"""


def varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def make_flp(path, samples=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = b"\x01\x02"
    for s in samples:
        p = (s + "\0").encode("utf-16-le")
        body += bytes([196]) + varint(len(p)) + p
    path.write_bytes(b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96)
                     + b"FLdt" + struct.pack("<I", len(body)) + body)
    return path


class FakeFLCase(unittest.TestCase):
    """Temporary home, projects and dest folders, plus a fake FL install.

    The fake runs under its own process name, so nothing here can touch a real
    FL Studio that happens to be open.
    """

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name).resolve()
        self.projects = self.tmp / "FL Studio Projects"
        self.dest = self.tmp / "dest"
        self.home = self.tmp / "home"
        self.trash = self.home / ".Trash"
        for d in (self.projects, self.dest, self.trash):
            d.mkdir(parents=True)
        self.log = self.tmp / "log"
        self.log.touch()
        name = f"FakeFL{os.getpid()}"[:15]
        app = self.tmp / "FL Studio 2099.app"
        exe = app / "Contents/MacOS" / name
        exe.parent.mkdir(parents=True)
        exe.write_text(SCRIPT)
        exe.chmod(0o755)
        for p in (mock.patch.object(flstudio, "PROCESS_NAME", name),
                  mock.patch.object(flstudio, "app_path", str(app)),
                  mock.patch.object(flstudio, "input_problem", return_value=None),
                  mock.patch.object(rendering, "CHECK_EVERY", 0.05),
                  mock.patch.dict(os.environ, HOME=str(self.home),
                                  FAKE_LOG=str(self.log), FAKE_MODE="")):
            p.start()
            self.addCleanup(p.stop)

    def fake(self, mode):
        os.environ["FAKE_MODE"] = mode

    def launches(self):
        return len(self.log.read_text().splitlines())
