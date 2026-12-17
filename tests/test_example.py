"""The packaged example: its pictures become the person's own uploads and its plan their draft."""
import json
import unittest
from unittest import mock

import helpers
import assets

cr = helpers.cr
EX = helpers.ROOT / "examples" / "pancake_morning"


class Packaged(unittest.TestCase):
    def test_the_plan_names_only_files_that_ship_with_it(self):
        draft = json.loads((EX / "plan.json").read_text(encoding="utf8"))["draft"]
        names = [r["path"] for r in draft["refs"]]
        for n in names:
            self.assertTrue((EX / n).is_file(), n)
        self.assertEqual(draft["pmode"], "scenes")
        self.assertEqual(draft["size"], "preview")            # a first render should be a quick one
        self.assertEqual(len(draft["film"]["clips"]), 3)
        for clip in draft["film"]["clips"]:
            self.assertTrue(set(clip["refs"]) <= set(names))
            self.assertTrue(clip["sections"]["shot"].strip())
        # nothing of a person's draft came along: no stage, no time stamp
        self.assertFalse({"updated", "status", "version", "stage_log", "from"} & set(draft))


class Loading(helpers.Sandbox):
    def setUp(self):
        super().setUp()
        assets.LIBRARY.unlink(missing_ok=True)
        p = mock.patch.object(cr, "UPLOADS", self.tmp / "uploads")
        p.start()
        self.patches.append(p)

    def tearDown(self):
        super().tearDown()
        assets.LIBRARY.unlink(missing_ok=True)

    def test_pictures_become_this_persons_uploads(self):
        got = cr.load_example("", "Ann")
        self.assertEqual(got["title"], "Pancake morning")
        refs = got["draft"]["refs"]
        self.assertEqual(len(refs), 3)
        for r in refs:
            f = helpers.ROOT / r["path"]
            self.assertEqual(f.parent, cr.UPLOADS)
            self.assertTrue(cr.privacy.can_see(f, "Ann"))
            self.assertFalse(cr.privacy.can_see(f, "Bob"))
        # the clips point at the same files as the references
        for clip in got["draft"]["film"]["clips"]:
            self.assertEqual(clip["refs"], [r["path"] for r in refs])

    def test_loading_twice_adds_nothing(self):
        first = cr.load_example("pancake_morning", "Ann")
        again = cr.load_example("pancake_morning", "Ann")
        self.assertEqual([r["path"] for r in first["draft"]["refs"]], [r["path"] for r in again["draft"]["refs"]])
        self.assertEqual(len(list(cr.UPLOADS.iterdir())), 3)

    def test_someone_else_gets_their_own_copies(self):
        ann = cr.load_example("", "Ann")
        with mock.patch.object(cr.time, "strftime", lambda *a: "20990101-000000"):
            bob = cr.load_example("", "Bob")
        self.assertFalse({r["path"] for r in ann["draft"]["refs"]} & {r["path"] for r in bob["draft"]["refs"]})
        self.assertEqual(len(list(cr.UPLOADS.iterdir())), 6)

    def test_no_such_example(self):
        with self.assertRaises(ValueError):
            cr.load_example("nothing_here", "Ann")
        with self.assertRaises(ValueError):                    # only a name inside examples/, never a path
            cr.load_example("../drafts", "Ann")


if __name__ == "__main__":
    unittest.main()
