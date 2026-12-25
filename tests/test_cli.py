import contextlib
import io
import json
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

    def stalling(self, *names):
        real = flprender.render

        def render(flp, *a, **kw):
            return ("blocked", 1, "stalled") if flp.stem in names else real(flp, *a, **kw)
        return mock.patch.object(flprender, "render", render)

    def skipped(self):
        f = self.dest / "skipped.txt"
        return f.read_text().split() if f.exists() else []

    def test_nothing_is_skip_listed_when_every_project_stalls(self):
        for n in "abc":
            fakefl.make_flp(self.projects / f"{n}.flp")
        with self.stalling("a", "b", "c"):
            self.assertIn("Every project so far", self.run_cli("--force", self.projects))
        self.assertEqual(self.skipped(), [])

    def test_stall_is_skip_listed_once_fl_is_known_to_work(self):
        self.projects = self.tmp / "p"
        a = fakefl.make_flp(self.projects / "a.flp")
        fakefl.make_flp(self.projects / "b.flp")
        with self.stalling("a"):
            self.run_cli(self.projects)
        self.assertEqual(self.skipped(), [str(a)])

    def test_bluetooth_microphone_is_reported_before_rendering(self):
        fakefl.make_flp(self.projects / "a.flp")
        with mock.patch.object(flprender.flstudio, "input_problem", return_value="mic"):
            with self.assertRaisesRegex(SystemExit, "mic"):
                self.run_cli(self.projects)
        self.assertEqual(self.launches(), 0)

    def test_automatic_mode_checks_format_and_permission_first(self):
        flp = fakefl.make_flp(self.projects / "a.flp")
        with self.assertRaisesRegex(SystemExit, "can't export flac"):
            self.run_cli("--mode", "auto", "--format", "flac", flp)
        with mock.patch.object(flprender.autoexport, "permission_problem", return_value="perm"):
            with self.assertRaisesRegex(SystemExit, "perm"):
                self.run_cli("--mode", "auto", flp)
        self.assertEqual(self.launches(), 0)

    def test_input_rate_is_read_from_the_default_microphone(self):
        def check(rate):
            items = [{"_name": "Speakers", "coreaudio_device_srate": 8000},
                     {"_name": "AirPods", "coreaudio_device_srate": rate,
                      "coreaudio_default_audio_input_device": "spaudio_yes"}]
            out = mock.Mock(stdout=json.dumps({"SPAudioDataType": [{"_items": items}]}))
            with mock.patch.object(flprender.flstudio.subprocess, "run", return_value=out):
                return fakefl.real_input_problem()
        self.assertIn("AirPods", check(24000))
        self.assertIsNone(check(48000))

    def test_serve_works_without_fl_installed(self):
        with mock.patch.object(flprender.flstudio, "app_path", "/nope.app"), \
                mock.patch.object(flprender, "serve_only") as serve:
            self.run_cli("--serve")
        serve.assert_called_once()
