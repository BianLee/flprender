import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import fakefl
import autoexport
import flstudio
import rendering


def control(path, role, name="", id="", value=None):
    return {"path": path, "role": role, "name": name, "id": id, "value": value}


class FakeScreen:
    """Answers the driver's commands the way FL's windows are expected to."""

    def __init__(self, hq=True, hq_stuck=False, readable=True, loads=True, crash=False):
        self.hq, self.hq_stuck, self.readable = hq, hq_stuck, readable
        self.loads, self.crash = loads, crash
        self.at, self.folder, self.typed, self.name = "main", None, "", None
        self.running, self.keys, self.exported_with_hq = True, [], None

    def windows(self):
        w = [control("0", "AXWindow", "FL Studio")]
        controls = {
            "main": [],
            "save": [control("1.0", "AXTextField", id="saveAsNameTextField"),
                     control("1.1", "AXButton", "Save", id="OKButton")],
            "render": [control("1.0", "AXButton", "Start"),
                       control("1.1", "AXCheckBox", "HQ for all plugins", value=int(self.hq))]
            if self.readable else [],
            "folder": [control("1.0", "AXTextField", id="saveAsNameTextField"),
                       control("1.1", "AXButton", "Save", id="OKButton"),
                       control("1.2.0", "AXTextField", id="PathTextField", value=self.typed)],
        }[self.at]
        if self.at != "main":
            w.append(control("1", "AXWindow", self.at))
        return [{**x, "controls": controls if i else []} for i, x in enumerate(w)]

    def __call__(self, command, pid, *args):
        if command == "state":
            return {"front": True, "windows": self.windows()}
        if command == "key":
            self.keys.append(args)
            if args[0] == "r" and self.loads:
                self.at = "save"
            elif args[0] == "g" and self.at == "save":
                self.at = "folder"
        elif command == "enter":
            assert self.at == "folder", "Return would save to the wrong folder"
            self.folder, self.at = self.typed, "save"
        elif command == "set" and args[0] == "1.2.0":
            self.typed = args[1]
        elif command == "set":
            self.name = args[1]
        elif command == "press" and self.at == "save":
            self.at = "render"
        elif command == "press" and args[0] == "1.1":
            self.hq = self.hq if self.hq_stuck else not self.hq
        elif command == "press":
            self.exported_with_hq = self.hq
            Path(self.folder, self.name).write_text("export")
            self.running = not self.crash
        return True


class AutoExport(fakefl.FakeFLCase):
    def setUp(self):
        super().setUp()
        self.flp = fakefl.make_flp(self.projects / "my beat" / "my song.flp")
        self.out = self.dest / "my song.mp3"

    def export(self, screen, fmt="mp3", **kw):
        out = self.dest / f"my song.{fmt}"
        real_run = subprocess.run

        def run(cmd, *a, **k):
            return mock.Mock(returncode=0) if cmd[0] == "open" else real_run(cmd, *a, **k)
        with mock.patch.object(autoexport, "drive", screen), \
                mock.patch.multiple(autoexport, POLL=0.01, DIALOG_TIMEOUT=0.2,
                                    LOAD_TIMEOUT=0.5), \
                mock.patch.multiple(flstudio, cpu_percent=lambda: 0.0, kill=mock.Mock(),
                                    wait_closed=lambda *a: True, wait_started=lambda t: 1,
                                    is_running=lambda: screen.running), \
                mock.patch.object(rendering, "DONE_STABLE", 0.1), \
                mock.patch.object(rendering.subprocess, "run", run):
            result = rendering.render(self.flp, {fmt: out}, 5, full_quality=True, **kw)
            self.assertTrue(flstudio.kill.called)
        return result[::2]

    def test_exports_with_hq_and_leaves_the_project_folder_alone(self):
        mine = self.flp.with_suffix(".mp3")
        mine.write_text("mine")
        screen = FakeScreen()
        self.assertEqual(self.export(screen), ("ok", "ok"))
        self.assertTrue(screen.exported_with_hq)
        self.assertEqual(self.out.read_text(), "export")
        self.assertEqual(mine.read_text(), "mine")
        self.assertEqual(screen.keys, [("r", "command,shift"), ("g", "command,shift")])

    def test_wav_uses_its_own_shortcut(self):
        screen = FakeScreen()
        self.assertEqual(self.export(screen, "wav")[0], "ok")
        self.assertEqual(screen.keys[0], ("r", "command"))

    def test_turns_hq_on_when_it_is_off(self):
        screen = FakeScreen(hq=False)
        self.assertEqual(self.export(screen)[0], "ok")
        self.assertTrue(screen.exported_with_hq)

    def refused(self, screen, status, text):
        got, msg = self.export(screen)
        self.assertEqual(got, status)
        self.assertIn(text, msg)
        self.assertIsNone(screen.exported_with_hq)
        self.assertFalse(self.out.exists())

    def test_refuses_when_hq_will_not_turn_on(self):
        self.refused(FakeScreen(hq=False, hq_stuck=True), "error", "couldn't turn on")

    def test_refuses_when_the_dialog_cannot_be_read(self):
        self.refused(FakeScreen(readable=False), "error", "can't be confirmed")

    def test_project_that_never_finishes_loading_is_blocked(self):
        self.refused(FakeScreen(loads=False), "blocked", "waiting on a message")

    def test_crash_while_exporting_is_flagged(self):
        self.assertEqual(self.export(FakeScreen(crash=True))[0], "error")
        self.assertFalse(self.out.exists())
        self.assertEqual(self.export(FakeScreen(crash=True), accept_suspect=True)[0], "suspect")


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("osascript"), "needs macOS")
class Driver(unittest.TestCase):
    def test_script_runs(self):
        r = subprocess.run(["osascript", "-l", "JavaScript", str(autoexport.DRIVER), "trusted"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsInstance(json.loads(r.stdout), bool)

    @unittest.skipUnless(os.environ.get("CI"), "takes over the screen")
    def test_saves_through_a_real_save_panel(self):
        self.assertTrue(autoexport.drive("trusted"), "no permission to control the screen")
        subprocess.run(["defaults", "write", "com.apple.TextEdit",
                        "NSShowAppCentricOpenPanelInsteadOfUntitledFile", "-bool", "false"])
        subprocess.run(["open", "-a", "TextEdit"], check=True)
        self.addCleanup(subprocess.run, ["pkill", "-x", "TextEdit"])
        time.sleep(5)
        pid = subprocess.check_output(["pgrep", "-x", "TextEdit"], text=True).split()[0]
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            target = Path(td).resolve() / "drivertest.rtf"
            drive = autoexport.drive

            def traced(*args):
                start = time.time()
                result = drive(*args)
                print(f"{time.time() - start:.1f}s {args} {json.dumps(result)[:3000]}")
                return result
            with mock.patch.object(autoexport, "drive", traced):
                autoexport.drive("state", pid)
                autoexport.drive("key", pid, "s", "command")
                autoexport.wait_for(pid, autoexport.save_panel, "no save panel")
                autoexport.choose_target(pid, target)
            for _ in range(50):
                if target.exists():
                    break
                time.sleep(0.2)
            self.assertTrue(target.exists(), list(Path(td).iterdir()))
