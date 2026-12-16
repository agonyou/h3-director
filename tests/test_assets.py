"""The asset library: what is known about each file follows it into any draft, fix and check."""
import json
import unittest
from unittest import mock

import helpers
import assets
import director
import fidelity


class Library(unittest.TestCase):
    def setUp(self):
        assets.LIBRARY.unlink(missing_ok=True)

    def tearDown(self):
        assets.LIBRARY.unlink(missing_ok=True)

    def test_remember_then_fill_only_gaps(self):
        assets.remember([{"path": "uploads/j1.jpg", "kind": "image", "role": "Biscuit walking", "labels": "Dog, side",
                          "looks": "small terrier, grey and white"}], "Captain")
        lib = assets.load()
        self.assertEqual(lib["uploads/j1.jpg"]["labels"], "Dog, side")
        self.assertEqual(lib["uploads/j1.jpg"]["by"], "Captain")
        # a new draft with the same file and nothing typed: filled; what is typed wins
        got = assets.fill({"path": str(helpers.ROOT / "uploads" / "j1.jpg"), "kind": "image", "role": "Biscuit on a stool"})
        self.assertEqual((got["role"], got["labels"], got["looks"]),
                         ("Biscuit on a stool", "Dog, side", "small terrier, grey and white"))
        self.assertEqual(assets.fill({"path": "uploads/other.jpg", "kind": "image"}), {"path": "uploads/other.jpg", "kind": "image"})

    def test_file_kind_still_works(self):
        # a helper named kind_of once replaced the file-kind one, and uploads broke
        self.assertEqual([director.kind_of(p) for p in ("a.jpg", "b.mp4", "c.mp3")], ["image", "video", "audio"])

    def test_handlers_do_not_hide_modules(self):
        # an "import director" inside do_POST made director local to the whole method: uploads failed with
        # "cannot access local variable 'director'"
        import ast
        tree = ast.parse((helpers.ROOT / "comfy_runner.py").read_text(encoding="utf8"))
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in ("do_GET", "do_POST")]:
            local = {a.asname or a.name for n in ast.walk(fn) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
            self.assertNotIn("director", local, fn.name)      # director comes from the enclosing ui(): never re-import it

    def test_same_upload_is_reused(self):
        body = b"same bytes " + helpers.uuid.uuid4().bytes
        with mock.patch.object(helpers.cr, "UPLOADS", helpers.TMP / "uploads_test"):
            helpers.cr.UPLOADS.mkdir(parents=True, exist_ok=True)
            self.assertIsNone(helpers.cr.same_upload(body))
            f = helpers.cr.UPLOADS / "x_photo.jpg"
            f.write_bytes(body)
            self.assertEqual(helpers.cr.same_upload(body), f)
            self.assertIsNone(helpers.cr.same_upload(body + b"!"))

    def test_tag_refs_fills_from_the_library(self):
        assets.remember([{"path": "uploads/w.jpg", "kind": "image", "labels": "Wookie, front", "looks": "shaggy brown fur"}])
        r = director.tag_refs([{"path": "uploads/w.jpg", "kind": "image"}])[0]
        self.assertEqual((r["tag"], r["labels"], r["looks"]), ("<Picture 1>", "Wookie, front", "shaggy brown fur"))

    def test_backfill_keeps_the_newest_wording(self):
        with mock.patch.object(assets, "ROOT", helpers.TMP / "lib_root"):
            root = assets.ROOT
            old, new = root / "drafts" / "people" / "a" / "history", root / "drafts" / "people" / "a"
            old.mkdir(parents=True, exist_ok=True)
            (old / "1.json").write_text(json.dumps({"refs": [{"path": "uploads/j.jpg", "kind": "image",
                                                              "labels": "Biscuit", "looks": "old note"}]}))
            (new / "current.json").write_text(json.dumps({"refs": [{"path": "uploads/j.jpg", "kind": "image",
                                                                    "labels": "Dog, side"}]}))
            import os, time
            os.utime(old / "1.json", (time.time() - 100, time.time() - 100))
            assets.backfill()
            e = assets.load()["uploads/j.jpg"]
            self.assertEqual(e["labels"], "Dog, side")           # newest wins
            self.assertEqual(e["looks"], "old note")             # an older draft still fills what the newest left empty


class FixAndCheckRead(unittest.TestCase):
    REFS = [{"path": str(helpers.ROOT / "tests" / ".tmp" / "nofile.jpg"), "kind": "image", "role": "Biscuit walking",
             "labels": "Dog, side", "looks": "A small terrier with grey, black and white fur, walking on the floor."}]

    def test_fix_is_told_labels_and_details(self):
        seen = {}

        def ask(system, content, n):
            seen["text"] = content[0]["text"]
            return {"summary": "s", "keep": "k", "shot": "x", "sound": "", "changes": "c"}
        ask.model = "m"
        secs = {"subjects": "<Subject 1> is Biscuit, from <Picture 1>.", "summary": "", "keep": "", "shot": "", "sound": ""}
        director.fix_prompt(None, "h3", secs, self.REFS, "he turned into a man", [], ask=ask)
        self.assertIn("<Picture 1> (image) - role: Biscuit walking; labels: Dog, side; details seen: A small terrier", seen["text"])
        director.fix_prompt(None, "other", secs, self.REFS, "x", [], plain="Biscuit walks.", ask=ask)
        self.assertIn("Reference files:\n<Picture 1> (image, file nofile.jpg) - role: Biscuit walking; labels: Dog, side",
                      seen["text"])

    def test_clip_check_knows_what_the_character_is(self):
        secs = {"subjects": "<Subject 1> is Biscuit, from <Picture 1>.",
                "keep": "<Subject 1>: fully_preserved", "shot": "Style.\n[Shot 1] At 00:00.000, <Subject 1> sits."}
        shots = fidelity.checklist(secs, self.REFS, 5)[0]
        want = [c["want"] for s in shots for c in s["checks"] if c["kind"] == "look"]
        self.assertEqual(len(want), 1, want)
        self.assertIn(", a dog, looks like its reference pictures", want[0])
        self.assertIn("its pictures show: A small terrier with grey, black and white fur", want[0])
        self.assertNotIn("floor", want[0])


if __name__ == "__main__":
    unittest.main()
