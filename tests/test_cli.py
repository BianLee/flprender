import contextlib
import io
import os
import sys
from unittest import mock

import fakefl
import flprender
from library import read_sources


class Cli(fakefl.FakeFLCase):
    def run_cli(self, *args):
        out = io.StringIO()
        argv = ["flprender.py", "--visible", "--mode", "headless",
                "--dest", str(self.dest), *map(str, args)]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(flprender, "start_player", return_value=None), \
                mock.patch.object(flprender.time, "sleep"), \
                mock.patch.object(flprender.signal, "signal"), \
                contextlib.redirect_stdout(out):
            flprender.main()
        return out.getvalue()

    def tracks(self):
        return {p.name for p in self.dest.glob("*.mp3")}

    def test_same_name_in_separate_runs(self):
        a = fakefl.make_flp(self.projects / "A/beat.flp")
        b = fakefl.make_flp(self.projects / "B/beat.flp")
        for flp in (a, b):
            os.utime(flp, (1, 1))
        self.run_cli(a.parent)
        self.run_cli(b.parent)
        self.assertEqual(read_sources(self.dest),
                         {"beat.mp3": str(a), "B__beat.mp3": str(b)})
        self.assertEqual(self.tracks(), {"beat.mp3", "B__beat.mp3"})
        self.run_cli(self.projects)
        self.assertEqual(self.launches(), 2)

    def test_dry_run_and_check_record_nothing(self):
        fakefl.make_flp(self.projects / "a.flp")
        self.run_cli("--dry-run", self.projects)
        self.run_cli("--check", self.projects)
        self.assertEqual(read_sources(self.dest), {})
        self.assertEqual(self.launches(), 0)

    def test_check_reports_already_rendered_projects(self):
        flp = fakefl.make_flp(self.projects / "a.flp", ["/nope/kick.wav"])
        self.run_cli("--render-anyway", flp)
        self.assertIn("missing: /nope/kick.wav", self.run_cli("--check", flp))

    def test_limit_ignores_skipped_projects(self):
        a = fakefl.make_flp(self.projects / "a.flp")
        fakefl.make_flp(self.projects / "b.flp")
        (self.dest / "skipped.txt").write_text(f"{a}\n")
        self.run_cli("--limit", "1", self.projects)
        self.assertEqual(self.tracks(), {"b.mp3"})

    def test_crash_is_retried(self):
        self.fake("crash_once")
        fakefl.make_flp(self.projects / "a.flp")
        self.assertIn("rendered 1/1", self.run_cli(self.projects))
        self.assertEqual((self.dest / "a.mp3").read_text(), "render\n")

    def test_moved_projects_are_not_rendered_again(self):
        flp = fakefl.make_flp(self.projects / "old/x/beat.flp")
        self.run_cli(self.projects)
        new = self.projects / "new/x/beat.flp"
        new.parent.mkdir(parents=True)
        flp.rename(new)
        self.run_cli(self.projects)
        self.assertEqual(self.launches(), 1)
        self.assertEqual(read_sources(self.dest), {"beat.mp3": str(new)})

    def test_serve_works_without_fl_installed(self):
        with mock.patch.object(flprender.flstudio, "app_path", "/nope.app"), \
                mock.patch.object(flprender, "serve_only") as serve:
            self.run_cli("--serve")
        serve.assert_called_once()
