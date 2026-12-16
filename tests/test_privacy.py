"""Each person sees only their own pictures and runs; a name can carry a passcode."""
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import comfy_runner as cr
import assets
import privacy
import refstudio


class Privacy(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        for name, val in (("ROOT", self.tmp), ("RUNS", self.tmp / "runs"), ("UPLOADS", self.tmp / "uploads"),
                          ("DRAFTS", self.tmp / "drafts")):
            p = mock.patch.object(cr, name, val)
            p.start()
            self.addCleanup(p.stop)
        for name, val in (("ROOT", self.tmp), ("LIBRARY", self.tmp / "assets.json")):
            p = mock.patch.object(assets, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "uploads").mkdir()
        (self.tmp / "drafts").mkdir()
        (self.tmp / "drafts" / "reviewers.txt").write_text("Boss\n", encoding="utf8")
        privacy._owners.clear()
        privacy.forget_shared()
        self.ann = self.pic("ann.png", "Ann")
        self.bob = self.pic("bob.png", "Bob")
        self.old = self.pic("old.png", "")

    def pic(self, name, owner):
        f = self.tmp / "uploads" / name
        f.write_bytes(b"\x89PNG" + name.encode())
        if owner:
            assets.update(f, owner, kind="image", role=name)
        return f

    def run_of(self, rid, owner, **more):
        d = self.tmp / "runs" / rid
        d.mkdir(parents=True)
        (d / "run.json").write_text(json.dumps({"id": rid, "owner": owner, **more}), encoding="utf8")
        (d / "out.png").write_bytes(b"x")
        return d / "out.png"

    def test_a_person_sees_their_own_pictures_only(self):
        self.assertTrue(privacy.can_see(self.ann, "ann"))            # names are not case-sensitive
        self.assertFalse(privacy.can_see(self.bob, "Ann"))
        self.assertFalse(privacy.can_see(self.ann, ""))              # nobody sees nothing
        self.assertFalse(privacy.can_see(self.old, "Ann"))           # from before names: the owner of the Director
        self.assertTrue(privacy.can_see(self.old, "Boss"))
        self.assertFalse(privacy.can_see(self.ann, "Boss"))          # the reviewer does not see into workspaces either
        self.assertFalse(privacy.can_see(self.tmp / "assets.json", "Ann"))

    def test_runs_and_their_files(self):
        mine = self.run_of("r1", "Ann")
        theirs = self.run_of("r2", "Bob")
        clip = self.run_of("r3", "", film="r1")
        self.assertTrue(privacy.can_see(mine, "Ann") and privacy.can_see(clip, "Ann"))
        self.assertFalse(privacy.can_see(theirs, "Ann"))
        self.assertFalse(privacy.can_see_run("r2", ""))
        trashed = self.tmp / "runs" / "_trash" / "t1" / "r9"
        trashed.mkdir(parents=True)
        (trashed / "run.json").write_text(json.dumps({"id": "r9", "owner": "Bob"}), encoding="utf8")
        self.assertFalse(privacy.can_see(trashed / "out.png", "Ann"))
        self.assertTrue(privacy.can_see(trashed / "out.png", "Bob"))

    def test_what_is_published_or_in_your_draft_is_shared(self):
        pub = self.tmp / "drafts" / "published"
        pub.mkdir()
        (pub / "p1.json").write_text(json.dumps({"refs": [{"path": "uploads/bob.png"}], "from": "runs/r2/out.png"}), encoding="utf8")
        self.run_of("r2", "Bob")
        self.assertTrue(privacy.can_see(self.bob, "Ann"))
        self.assertTrue(privacy.can_see_run("r2", "Ann"))
        d = cr.draft_dir("Cy")
        (d / "current.json").write_text(json.dumps({"refs": [{"path": str(self.old)}]}), encoding="utf8")
        self.assertTrue(privacy.can_see(self.old, "Cy"))             # an old shared picture their draft already uses
        self.assertFalse(privacy.can_see(self.ann, "Cy"))

    def test_the_library_lists_only_what_you_may_see(self):
        lib = refstudio.library(see=lambda f: privacy.can_see(f, "Ann"))
        self.assertEqual([f["role"] for f in lib], ["ann.png"])

    def test_a_name_with_a_passcode_needs_it(self):
        self.assertFalse(privacy.locked("Ann"))
        with self.assertRaisesRegex(ValueError, "at least 4"):
            privacy.set_pin("Ann", "12")
        key = privacy.set_pin("Ann", "tulip-7")
        self.assertTrue(privacy.locked("ann") and privacy.key_ok("Ann", key))
        self.assertFalse(privacy.key_ok("Ann", "") or privacy.key_ok("Ann", "x" * 64))
        self.assertEqual(privacy.check("Ann", "tulip-7"), key)
        self.assertEqual(privacy.check("Ann", "tulip-8"), "")
        self.assertNotIn("tulip", (self.tmp / "drafts" / "people" / "ann" / "lock.json").read_text())
        new = privacy.set_pin("Ann", "another-one")                  # a new passcode: devices with the old key are out
        self.assertFalse(privacy.key_ok("Ann", key))
        self.assertTrue(privacy.key_ok("Ann", new))
        privacy.set_pin("Ann", "")
        self.assertFalse(privacy.locked("Ann"))


if __name__ == "__main__":
    unittest.main()
