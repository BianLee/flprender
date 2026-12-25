import os
import threading
import time
from unittest import mock

import fakefl
import flstudio
import rendering


class HeadlessRender(fakefl.FakeFLCase):
    def setUp(self):
        super().setUp()
        self.folder = self.projects / "my beat"
        self.flp = fakefl.make_flp(self.folder / "my song.flp")
        self.out = self.dest / "my song.mp3"

    def render(self, **kw):
        kw = {"timeout": 20, "hidden": False, **kw}
        return rendering.render(self.flp, {"mp3": self.out}, **kw)[::2]

    def test_existing_export_beside_project_is_untouched(self):
        mine = self.folder / "my song.mp3"
        mine.write_text("my export")
        self.assertEqual(self.render(), ("ok", "ok"))
        self.assertEqual(mine.read_text(), "my export")
        self.assertEqual(self.out.read_text(), "render\n")

    def test_split_render_keeps_unrelated_files(self):
        self.fake("split")
        mine = self.folder / "my song_final.mp3"
        mine.write_text("my export")
        status, msg = self.render()
        self.assertEqual(status, "ok")
        self.assertIn("2 stems", msg)
        self.assertEqual(self.out.read_text(), "Master\n")
        self.assertEqual({p.name for p in self.folder.iterdir()},
                         {"my song.flp", "my song_final.mp3"})

    def test_keep_stems(self):
        self.fake("split")
        self.render(keep_stems=True)
        self.assertEqual({p.name for p in (self.folder / "my song_stems").iterdir()},
                         {"my song_Insert 1.mp3", "my song_Current.mp3"})

    def test_staging_links_samples_and_cleanup_spares_them(self):
        (self.folder / "samples").mkdir()
        kick = self.folder / "samples" / "kick.wav"
        kick.write_text("kick")
        (self.folder / "Backup").mkdir()
        with rendering.staged(self.flp) as copy:
            self.assertNotIn(" ", str(copy))
            self.assertEqual((copy.parent / "samples/kick.wav").read_text(), "kick")
            self.assertFalse((copy.parent / "Backup").exists())
        self.assertFalse(copy.parent.exists())
        self.assertEqual(kick.read_text(), "kick")

    def test_crash_is_not_reported_as_done(self):
        self.fake("crash")
        self.assertEqual(self.render()[0], "error")
        self.assertFalse(self.out.exists())

    def test_last_crash_is_kept_but_flagged(self):
        self.fake("crash")
        self.assertEqual(self.render(accept_suspect=True)[0], "suspect")
        self.assertEqual(self.out.read_text(), "partial\n")

    def test_crash_never_replaces_an_earlier_track(self):
        self.fake("crash")
        self.out.write_text("good")
        self.assertEqual(self.render(accept_suspect=True)[0], "error")
        self.assertEqual(self.out.read_text(), "good")

    def test_no_output_is_an_error(self):
        self.fake("nothing")
        self.assertEqual(self.render()[0], "error")

    def test_fl_ignoring_quit_is_force_killed(self):
        self.fake("stubborn")
        with mock.patch.object(flstudio, "cpu_percent", return_value=100.0):
            status, msg = self.render(timeout=1)
        self.assertEqual(status, "error")
        self.assertIn("timed out", msg)
        self.assertFalse(flstudio.is_running())

    def test_vanished_project_is_an_error(self):
        self.flp.unlink()
        self.assertEqual(self.render()[0], "error")


class GuiExport(fakefl.FakeFLCase):
    def setUp(self):
        super().setUp()
        self.flp = fakefl.make_flp(self.projects / "a" / "song.flp")
        self.out = self.dest / "song.mp3"
        r, w = os.pipe()
        self.stdin = os.fdopen(r)
        self.addCleanup(self.stdin.close)
        self.addCleanup(os.close, w)

    def export(self, write):
        t = threading.Thread(target=write)
        with mock.patch.object(rendering.subprocess, "run", side_effect=lambda *a, **k: t.start()), \
                mock.patch.object(flstudio, "kill"), \
                mock.patch.object(flstudio, "cpu_percent", return_value=0.0), \
                mock.patch.object(rendering, "DONE_STABLE", 0.6), \
                mock.patch.object(rendering.sys, "stdin", self.stdin), \
                mock.patch("builtins.print"):
            result = rendering.gui_export(self.flp, {"mp3": self.out}, False, 10)
        t.join()
        return result

    def test_waits_for_the_export_to_finish(self):
        def write():
            time.sleep(0.05)
            for _ in range(6):
                with open(self.flp.with_suffix(".mp3"), "a") as f:
                    f.write("chunk ")
                time.sleep(0.2)
        self.assertEqual(self.export(write)[0], "ok")
        self.assertEqual(self.out.read_text(), "chunk " * 6)

    def test_only_fresh_stems_are_removed(self):
        mine = self.flp.with_name("song_final.mp3")
        mine.write_text("mine")
        os.utime(mine, (1, 1))

        def write():
            time.sleep(0.05)
            for s in ("Kick", "Master"):
                self.flp.with_name(f"song_{s}.mp3").write_text(s)
        self.assertEqual(self.export(write)[0], "ok")
        self.assertEqual(self.out.read_text(), "Master")
        self.assertEqual(mine.read_text(), "mine")
        self.assertEqual([p.name for p in self.trash.iterdir()], ["song_Kick.mp3"])
