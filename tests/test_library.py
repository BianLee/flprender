import fakefl
from flp_parse import missing_samples
from library import dest_basenames, find_projects


class Naming(fakefl.FakeFLCase):
    def flps(self, *rel):
        return [fakefl.make_flp(self.projects / r) for r in rel]

    def test_shared_names_get_folder_prefix(self):
        a, b = self.flps("x/beat.flp", "y/beat.flp")
        self.assertEqual(dest_basenames([a, b]), {a: "x__beat", b: "y__beat"})

    def test_same_folder_and_project_name(self):
        a, b = self.flps("x/j/beat.flp", "y/j/beat.flp")
        self.assertEqual(set(dest_basenames([a, b]).values()), {"j__beat", "j__beat (2)"})

    def test_name_owned_by_another_project_is_not_reused(self):
        a, b = self.flps("x/beat.flp", "y/Beat.flp")
        self.assertEqual(dest_basenames([b], {"beat.mp3": str(a)}), {b: "y__Beat"})

    def test_name_is_stable_when_a_namesake_appears(self):
        a, b = self.flps("x/beat.flp", "y/beat.flp")
        self.assertEqual(dest_basenames([a, b], {"beat.mp3": str(a)}),
                         {a: "beat", b: "y__beat"})

    def test_moved_project_keeps_its_name(self):
        new, = self.flps("2026/x/beat.flp")
        old = self.projects / "2025/x/beat.flp"
        self.assertEqual(dest_basenames([new], {"beat.mp3": str(old)}), {new: "beat"})

    def test_deleted_project_from_elsewhere_keeps_its_track(self):
        new, = self.flps("y/beat.flp")
        gone = self.projects / "x/beat.flp"
        self.assertEqual(dest_basenames([new], {"beat.mp3": str(gone)}), {new: "y__beat"})

    def test_projects_are_absolute(self):
        self.flps("a.flp")
        import os
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.projects)
        self.assertTrue(all(p.is_absolute() for p in find_projects(["."], False)))


class Parsing(fakefl.FakeFLCase):
    def test_missing_and_present_samples(self):
        kick = self.tmp / "kick.wav"
        kick.touch()
        flp = fakefl.make_flp(self.projects / "a.flp", [str(kick), "/nope/snare.wav"])
        self.assertEqual(missing_samples(flp), ["/nope/snare.wav"])

    def test_truncated_file_is_unreadable(self):
        flp = fakefl.make_flp(self.projects / "a.flp", ["/nope/snare.wav"])
        flp.write_bytes(flp.read_bytes()[:-4])
        self.assertIsNone(missing_samples(flp))

    def test_factory_samples_follow_the_selected_fl(self):
        flp = fakefl.make_flp(self.projects / "a.flp", ["%FLStudioFactoryData%/k.wav"])
        self.assertEqual(len(missing_samples(flp)), 1)
        data = self.tmp / "FL Studio 2099.app/Contents/Resources/FL"
        data.mkdir(parents=True)
        (data / "k.wav").touch()
        self.assertEqual(missing_samples(flp), [])
