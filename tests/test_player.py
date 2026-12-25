import http.client
import json
import urllib.parse

import fakefl
from library import read_sources, write_sources
from player import start_player

HEADER = {"X-Flprender": "1"}


class Player(fakefl.FakeFLCase):
    def setUp(self):
        super().setUp()
        url = start_player(self.dest, 18765)
        self.port = urllib.parse.urlsplit(url).port

    def request(self, method, path, headers=None, **params):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(c.close)
        query = "?" + urllib.parse.urlencode(params) if params else ""
        c.request(method, path + query, headers=headers or {})
        r = c.getresponse()
        return r.status, r.read()

    def post(self, path, **params):
        status, body = self.request("POST", path, HEADER, **params)
        self.assertEqual(status, 200)
        return json.loads(body)

    def track(self, rel, project=None):
        p = self.dest / rel
        p.parent.mkdir(exist_ok=True)
        p.write_text("audio")
        if project:
            flp = fakefl.make_flp(self.projects / project)
            write_sources(self.dest, {**read_sources(self.dest), rel: str(flp)})
            return flp

    def test_delete_trashes_track_and_project(self):
        flp = self.track("beat.mp3", "beat.flp")
        self.assertTrue(self.post("/delete", name="beat.mp3")["ok"])
        self.assertFalse(flp.exists())
        self.assertEqual({p.name for p in self.trash.iterdir()}, {"beat.mp3", "beat.flp"})
        self.assertEqual(read_sources(self.dest), {})

    def test_delete_in_subfolder_spares_the_namesakes_project(self):
        flp = self.track("beat.mp3", "beat.flp")
        self.track("sub/beat.mp3")
        self.assertTrue(self.post("/delete", name="beat.mp3", dir="sub")["ok"])
        self.assertTrue(flp.exists())
        self.assertTrue((self.dest / "beat.mp3").exists())
        self.assertIn("beat.mp3", read_sources(self.dest))

    def test_track_moved_to_subfolder_still_finds_its_project(self):
        flp = self.track("beat.mp3", "beat.flp")
        (self.dest / "sub").mkdir()
        (self.dest / "beat.mp3").rename(self.dest / "sub/beat.mp3")
        self.post("/delete", name="beat.mp3", dir="sub")
        self.assertFalse(flp.exists())

    def test_rename_updates_every_format(self):
        flp = self.track("beat.mp3", "beat.flp")
        self.track("beat.wav", "beat.flp")
        self.assertTrue(self.post("/rename", name="beat.mp3", to="new")["ok"])
        new = str(flp.with_name("new.flp"))
        self.assertEqual(read_sources(self.dest), {"new.mp3": new, "beat.wav": new})

    def test_rename_refuses_to_overwrite(self):
        flp = self.track("beat.mp3", "beat.flp")
        self.track("other.mp3")
        self.assertFalse(self.post("/rename", name="beat.mp3", to="other")["ok"])
        self.assertTrue(flp.exists())

    def test_other_websites_are_refused(self):
        flp = self.track("beat.mp3", "beat.flp")
        status, _ = self.request("POST", "/delete", {"Origin": "https://evil.example"},
                                 name="beat.mp3")
        self.assertEqual(status, 403)
        for method in ("GET", "POST"):
            status, _ = self.request(method, "/list", {**HEADER, "Host": "evil.example"})
            self.assertEqual(status, 403)
        self.assertTrue(flp.exists())

    def test_ranges(self):
        self.track("beat.mp3")
        for rng, want in (("bytes=1-2", (206, b"ud")), ("bytes=-2", (206, b"io")),
                          ("bytes=99-", (416, b""))):
            self.assertEqual(self.request("GET", "/f/beat.mp3", {"Range": rng}), want)

    def test_folder_with_percent_sign(self):
        self.track("50%25/beat.mp3")
        status, body = self.request("GET", "/list", dir="50%25")
        self.assertEqual((status, len(json.loads(body)["files"])), (200, 1))
