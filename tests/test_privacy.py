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

    def saved_workflow(self):
        """A saved workflow with a picture, a prompt and a seed, in a workflows/ folder of its own."""
        d = self.tmp / "workflows"
        d.mkdir()
        g = {"1": {"class_type": "LoadImage", "inputs": {"image": "start.png"}},
             "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a dog", "clip": ["3", 0]}},
             "3": {"class_type": "Other", "inputs": {"path": "x", "seed": 5}}}
        (d / "mine.json").write_text(json.dumps(g), encoding="utf8")
        p = mock.patch.object(cr, "WF_DIRS", [d])
        p.start()
        self.addCleanup(p.stop)
        return d / "mine.json"

    def test_the_page_cannot_have_a_saved_workflow_read_files(self):
        wf = self.saved_workflow()
        secret = self.tmp / "drafts" / "secret.json"
        secret.write_text("BOB'S IDEA", encoding="utf8")

        class Comfy:
            def upload(self, p):
                return "up_" + pathlib.Path(p).name

        # "@path" from the page stays the text it is: nothing is read
        path, vals = cr.page_values("mine", {"2.text": "@" + str(secret)}, "Ann")
        self.assertEqual(path, wf)
        run = cr.start_run(Comfy(), path, vals, owner="Ann")[0]
        self.assertEqual(run["values"]["2.text"], "@" + str(secret))
        self.assertNotIn("BOB'S IDEA", (self.tmp / "runs" / run["id"] / "graph_api.json").read_text(encoding="utf8"))
        # the command line still reads it
        g = cr.load_graph(wf)
        self.assertEqual(cr.apply_values(g, {"2.text": "@" + str(secret)}, Comfy(), {})["2.text"], "BOB'S IDEA")

        # a picture field: what the workflow holds, or this person's own upload; nothing else
        self.assertEqual(cr.page_values("mine", {"1.image": "start.png"}, "Ann")[1], {"1.image": "start.png"})
        self.assertEqual(cr.page_values("mine", {"1.image": "uploads/ann.png"}, "Ann")[1],
                         {"1.image": str(self.ann.resolve())})
        for bad in ("uploads/bob.png", str(self.bob), "uploads/../drafts/secret.json", str(secret), "uploads/none.png", 7):
            with self.assertRaises(ValueError, msg=bad):
                cr.page_values("mine", {"1.image": bad}, "Ann")
        with self.assertRaises(ValueError):                      # an input the page never shows
            cr.page_values("mine", {"3.path": str(secret)}, "Ann")

    def test_the_page_names_a_saved_workflow_not_a_file(self):
        wf = self.saved_workflow()
        other = self.run_of("r9", "Bob").parent / "graph_api.json"
        other.write_text(wf.read_text(encoding="utf8"), encoding="utf8")
        self.assertEqual(cr.find_workflow("mine", paths=False), wf)
        self.assertEqual(cr.find_workflow(str(other)), other)                 # the command line may
        for bad in (str(other), "../runs/r9/graph_api", "..", "", None, "sub/mine"):
            with self.assertRaises(FileNotFoundError, msg=bad):
                cr.find_workflow(bad, paths=False)

    def test_errors_for_the_page_do_not_name_this_pcs_folder(self):
        try:
            (self.tmp / "runs" / "nope" / "run.json").read_text()
        except OSError as e:
            said = cr.tell(e)
        self.assertNotIn(str(self.tmp), said)
        self.assertNotIn(str(self.tmp).replace("\\", "\\\\"), said)
        self.assertIn("nope", said)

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
