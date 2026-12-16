"""Deleting a run: it moves to runs/_trash, a film takes its own clips, and nothing still in use breaks."""
import shutil
from unittest import mock

from helpers import Sandbox, cr, director, make_video, secs_for

import iterate

L = secs_for(5.9)


class Delete(Sandbox):
    def setUp(self):
        super().setUp()
        self.p = mock.patch.object(director, "build_graph", lambda *a, **k: {})
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def ids(self):
        return {r["id"] for r in cr.load_runs(1000)}

    def test_a_take_goes_to_the_trash(self):
        rec = self.take(make_video("a", L))
        cr.delete_run(rec["id"])
        self.assertNotIn(rec["id"], self.ids())
        self.assertTrue((cr.RUNS / cr.TRASH / rec["id"] / rec["id"] / "run.json").is_file())
        self.assertTrue((cr.RUNS / cr.TRASH / rec["id"] / "deleted.json").is_file())

    def test_a_film_takes_its_clips_but_keeps_one_a_newer_version_uses(self):
        film = self.film([make_video("a", L), make_video("b", L)])
        v2 = cr.redo_film_clip(self.comfy, film["id"], 2, {"shot": "[Shot 1] new"}, {}, "")
        v2 = cr.read_run(v2["id"])
        v2["status"] = "done"
        cr.save_run(v2)
        out = cr.delete_run(film["id"])
        self.assertEqual(out["clips_kept"], [film["parts"][0]])      # v2 still plays clip 1 of v1
        left = self.ids()
        self.assertNotIn(film["id"], left)
        self.assertIn(film["parts"][0], left)
        self.assertNotIn(film["parts"][1], left)
        self.assertIsNone(cr.read_run(v2["id"])["based_on"])          # v1 had nothing before it

    def test_deleting_a_middle_version_keeps_the_versions_linked(self):
        film = self.film([make_video("a", L)])
        v2 = cr.redo_film_clip(self.comfy, film["id"], 1, {"shot": "[Shot 1] v2"}, {}, "")
        v2.update(status="done"); cr.save_run(v2)
        v3 = cr.redo_film_clip(self.comfy, v2["id"], 1, {"shot": "[Shot 1] v3"}, {}, "")
        v3.update(status="done"); cr.save_run(v3)
        cr.delete_run(v2["id"])
        self.assertEqual(cr.read_run(v3["id"])["based_on"], film["id"])
        self.assertEqual(cr.newest_version(film["id"]), v3["id"])

    def test_a_chained_films_latents_go_with_it(self):
        film = self.film([make_video("a", L)])
        rec = cr.read_run(film["id"])
        rec["chain"] = f"director_chain/{film['id']}"
        cr.save_run(rec)
        lat = cr.COMFY_DIR / "output" / rec["chain"]
        lat.mkdir(parents=True)
        (lat / "clip_00001.safetensors").write_bytes(b"x")
        cr.delete_run(film["id"])
        self.assertFalse(lat.exists())                              # renamed aside on ComfyUI's own drive, not copied
        self.assertTrue((lat.parent / cr.TRASH / film["id"] / "clip_00001.safetensors").is_file())

    def test_a_file_that_is_open_leaves_everything_where_it_was(self):
        film = self.film([make_video("a", L), make_video("b", L)])
        real, n = cr.os.rename, []

        def rename(src, dst):
            n.append(src)
            if len(n) == 3:                                         # the film and clip 1 moved; clip 2 is "open"
                raise PermissionError("in use")
            return real(src, dst)
        with mock.patch.object(cr.os, "rename", rename), self.assertRaisesRegex(ValueError, "open"):
            cr.delete_run(film["id"])
        self.assertTrue({film["id"], *film["parts"]} <= self.ids())  # all back in the list
        self.assertFalse((cr.RUNS / cr.TRASH / film["id"]).exists())
        cr.delete_run(film["id"])                                    # and it can be deleted once the file is closed
        self.assertNotIn(film["id"], self.ids())

    def test_not_while_it_is_being_checked(self):
        rec = self.take(make_video("a", L))
        jid = cr.queue_monitor(cr.read_run(rec["id"]))
        with self.assertRaisesRegex(ValueError, "checked or fixed"):
            cr.delete_run(rec["id"])
        cr.JOBS[jid]["status"] = "done"
        cr.delete_run(rec["id"])
        self.assertNotIn(rec["id"], self.ids())

    def test_a_take_that_fixed_a_deleted_take_links_to_the_one_before(self):
        a, b, c = (self.take(make_video("a", L)) for _ in range(3))
        b["fixes"] = a["id"]; cr.save_run(b)
        c["fixes"] = b["id"]; cr.save_run(c)
        cr.delete_run(b["id"])
        self.assertEqual(cr.read_run(c["id"])["fixes"], a["id"])

    def test_a_deleted_still_used_as_a_reference_is_still_found(self):
        still = self.take(status="done")
        pic = cr.RUNS / still["id"] / "still_00001_.png"
        shutil.copyfile(self.refs()[0]["path"], pic)
        ref = [{"path": str(pic), "kind": "image", "role": "Rex"}]
        cr.delete_run(still["id"])
        self.assertFalse(pic.exists())
        found = cr.abs_refs(ref)[0]["path"]
        self.assertTrue(cr.pathlib.Path(found).is_file())
        self.assertIn(cr.TRASH, found)

    def test_what_it_refuses(self):
        film = self.film([make_video("a", L)])
        with self.assertRaisesRegex(ValueError, "delete the film instead"):
            cr.delete_run(film["parts"][0])
        busy = self.take(status="running")
        with self.assertRaisesRegex(ValueError, "cancel it first"):
            cr.delete_run(busy["id"])
        rec = self.take(make_video("b", L))
        rec["iterate"] = {"status": "running", "current": rec["id"]}
        cr.save_run(rec)
        with self.assertRaisesRegex(ValueError, "stop the iteration"):
            cr.delete_run(rec["id"])
        self.assertIn(rec["id"], self.ids())
