"""Reference Studio: the words for each kind of change, variants as runs, keeping one as a version, and the trash."""
import shutil
from unittest import mock

from helpers import Sandbox, assets, cr, make_picture

import refstudio


class Studio(Sandbox):
    def setUp(self):
        super().setUp()
        self.up = mock.patch.object(cr, "UPLOADS", self.tmp / "uploads")
        self.up.start()
        self.comfy.upload = lambda p: p.name
        self.biscuit = make_picture(self.tmp / "uploads" / "biscuit.png")
        self.wookiee = make_picture(self.tmp / "uploads" / "wookiee.png")
        assets.update(self.biscuit, kind="image", role="Biscuit", labels="Dog, front")
        assets.update(self.wookiee, kind="image", role="Wookiee", labels="Wookiee, side")

    def tearDown(self):
        for p in (self.biscuit, self.wookiee):
            assets.remove(p)
        for k in [k for k in assets.load() if "/.tmp/" in k]:
            assets.remove(cr.ROOT / k)
        self.up.stop()
        super().tearDown()

    def make(self, **d):
        return refstudio.make(self.comfy, {"base": str(self.biscuit), "donor": str(self.wookiee), "kind": "face",
                                           "count": 2, **d}, {}, "Ann")

    def finish(self, rid):
        rec = cr.read_run(rid)
        shutil.copyfile(self.biscuit, cr.RUNS / rid / "ref_00001_.png")
        rec.update(status="done", outputs=["ref_00001_.png"])
        cr.save_run(rec)
        return rec

    def test_the_words_name_what_is_kept_and_what_is_taken(self):
        p = self.make(preview=True)["prompts"][0]
        self.assertIn("Redraw <image1> (Biscuit).", p)
        self.assertIn("Keep exactly as in <image1>: body and pose, clothes, place and light, framing.", p)
        self.assertIn("face from <image2> (Wookiee)", p)
        p = self.make(preview=True, kind="place", keep=["face"])["prompts"][0]
        self.assertIn("Keep exactly as in <image1>: face and markings.", p)
        self.assertIn("place from <image2> (Wookiee)", p)

    def test_views_make_one_picture_each_and_need_no_second_picture(self):
        out = self.make(kind="view", views=["front", "back"], donor="")
        self.assertEqual(len(out["runs"]), 2)
        recs = [cr.read_run(r) for r in out["runs"]]
        self.assertEqual([r["refmake"]["label"] for r in recs], ["Front", "Back"])
        self.assertEqual(len(recs[0]["still"]["refs"]), 1)
        self.assertIn("seen from behind", recs[1]["still"]["prompt"])

    def test_what_it_refuses(self):
        with self.assertRaisesRegex(ValueError, "whose face"):
            self.make(donor="")
        with self.assertRaisesRegex(ValueError, "what should be different"):
            self.make(kind="free", text="")
        with self.assertRaisesRegex(ValueError, "at least one view"):
            self.make(kind="view", views=[])

    def test_your_own_words_are_sent_as_they_are(self):
        out = self.make(prompt="Redraw <image1> with a red bandana.", count=1)
        self.assertEqual(cr.read_run(out["runs"][0])["still"]["prompt"], "Redraw <image1> with a red bandana.")

    def test_variants_wait_in_the_queue_with_both_pictures_wired(self):
        out = self.make()
        self.assertEqual(len(out["runs"]), 2)
        rec = cr.read_run(out["runs"][0])
        self.assertEqual((rec["kind"], rec["status"], rec["owner"]), ("still", "waiting", "Ann"))
        self.assertEqual(rec["refmake"]["how"], "Face from Wookiee")
        g = cr.json.loads((cr.RUNS / rec["id"] / "graph_api.json").read_text())
        self.assertEqual(sum(n["class_type"] == "LoadImage" for n in g.values()), 2)
        self.assertEqual([m["status"] for m in refstudio.made("Ann")], ["waiting", "waiting"])
        self.assertEqual(refstudio.made("Bob"), [])

    def test_keeping_a_variant_makes_a_new_version_that_outlives_the_run(self):
        rid = self.make(count=1)["runs"][0]
        with self.assertRaisesRegex(ValueError, "no picture yet"):
            refstudio.keep(rid)
        self.finish(rid)
        # the test picture has the same bytes as the original: make the variant differ, as a real one does
        (cr.RUNS / rid / "ref_00001_.png").write_bytes(self.biscuit.read_bytes() + b"x")
        got = refstudio.keep(rid, "version", "Ann")
        fam = [f for f in refstudio.library() if f["root"] == assets.key(self.biscuit)][0]
        self.assertEqual([v["name"] for v in fam["versions"]], ["Original", "Version 2"])
        self.assertEqual((fam["role"], fam["versions"][1]["how"]), ("Biscuit", "Face from Wookiee"))
        self.assertEqual(refstudio.made("Ann"), [])                   # sorted: no longer "made, not kept"
        cr.delete_run(rid)
        self.assertTrue((cr.ROOT / got["path"]).is_file())            # the kept copy lives in uploads/

    def test_saved_as_its_own_reference_starts_a_family(self):
        rid = self.make(count=1)["runs"][0]
        self.finish(rid)
        (cr.RUNS / rid / "ref_00001_.png").write_bytes(self.biscuit.read_bytes() + b"y")
        got = refstudio.keep(rid, "own", "Ann")
        roots = {f["root"] for f in refstudio.library()}
        self.assertIn(assets.key(cr.ROOT / got["path"]), roots)
        self.assertEqual(len([f for f in refstudio.library() if f["root"] == assets.key(self.biscuit)][0]["versions"]), 1)

    def test_a_version_in_someones_open_draft_cannot_be_deleted(self):
        cr.draft_put({"refs": [{"path": cr.rel_path(self.wookiee), "kind": "image", "role": "Wookiee"}]}, owner="Ann")
        with self.assertRaisesRegex(ValueError, "open draft of"):
            refstudio.forget(self.wookiee)
        refstudio.forget(self.biscuit, "Ann")
        self.assertFalse(self.biscuit.exists())
        self.assertTrue((cr.UPLOADS / refstudio.TRASH / "biscuit.png").is_file())
        self.assertNotIn(assets.key(self.biscuit), assets.load())

    def test_the_trash_gives_a_deleted_variant_back(self):
        rid = self.make(count=1)["runs"][0]
        self.finish(rid)
        cr.delete_run(rid)
        t = refstudio.trash_list("Ann")
        self.assertEqual([(x["id"], x["how"]) for x in t], [(rid, "Face from Wookiee")])
        self.assertEqual(refstudio.trash_list("Bob"), [])
        refstudio.restore(t[0]["trash"])
        self.assertEqual(cr.read_run(rid)["status"], "done")
        self.assertEqual(refstudio.trash_list("Ann"), [])
        self.assertEqual(len(refstudio.made("Ann")), 1)

    # ---- a character build: face, clothes, place, then views, as one chained workflow
    def build(self, **d):
        return refstudio.make(self.comfy, {"base": str(self.biscuit), "kind": "build", "views": ["front", "back"],
                                           "steps": {"face": [str(self.wookiee), str(self.wookiee2)],
                                                     "place": str(self.wookiee)}, **d}, {}, "Ann")

    def test_a_build_is_one_workflow_where_each_step_redraws_the_one_before(self):
        self.wookiee2 = make_picture(self.tmp / "uploads" / "wookiee2.png")
        with mock.patch.object(cr, "ROOT", cr.ROOT), mock.patch.object(refstudio, "BUILD_FILE", "_test_build.json"):
            out = self.build()
        (cr.ROOT / "workflows" / "api" / "_test_build.json").unlink()
        self.assertEqual(len(out["runs"]), 1)                        # one run, the models load once
        rec = cr.read_run(out["runs"][0])
        self.assertEqual([s["tag"] for s in rec["refmake"]["stages"]], ["s1_face", "s2_place", "v3_front", "v4_back"])
        g = cr.json.loads((cr.RUNS / rec["id"] / "graph_api.json").read_text())
        enc = {n["_meta"]["title"]: n["inputs"] for n in g.values() if n["class_type"] == "TextEncodeQwenImage21"}
        face, place = enc["s1_face: the words"], enc["s2_place: the words"]
        self.assertEqual(g[face["images.image_1"][0]]["class_type"], "LoadImage")        # step 1: the picture itself
        self.assertEqual(g[place["images.image_1"][0]]["class_type"], "VAEDecode")       # step 2: step 1's result
        self.assertEqual(g[place["images.image_1"][0]]["inputs"]["samples"][0],
                         next(k for k, n in g.items() if n.get("_meta", {}).get("title") == "s1_face"))
        self.assertIn("images.image_3", face)                         # two pictures of the face
        self.assertIn("<image2> and <image3>", face["prompt"])
        self.assertIn("the same face in each", face["prompt"])
        for v in ("v3_front: the words", "v4_back: the words"):       # the views: the character after the face step,
            self.assertEqual(enc[v]["images.image_1"], place["images.image_1"])   # not lit by the place
        self.assertEqual(sum(n["class_type"] == "SaveImage" for n in g.values()), 4)

    def test_a_builds_pictures_are_kept_one_by_one(self):
        self.wookiee2 = make_picture(self.tmp / "uploads" / "wookiee2.png")
        with mock.patch.object(refstudio, "BUILD_FILE", "_test_build.json"):
            rid = self.build()["runs"][0]
        (cr.ROOT / "workflows" / "api" / "_test_build.json").unlink()
        rec = cr.read_run(rid)
        outs = []
        for i, s in enumerate(rec["refmake"]["stages"]):
            name = f"Biscuit_build_{s['tag']}_00001_.png"
            (cr.RUNS / rid / name).write_bytes(self.biscuit.read_bytes() + bytes([i + 1]))
            outs.append(name)
        rec.update(status="done", outputs=outs)
        cr.save_run(rec)
        made = refstudio.made("Ann")
        self.assertEqual([m["label"] for m in made], ["Step 1 · Face", "Step 2 · Place", "Step 3 · Front", "Step 4 · Back"])
        self.assertEqual(made[1]["how"], "Face from Wookiee + Place from Wookiee")
        refstudio.keep(rid, "version", "Ann", file=made[1]["file"])
        self.assertEqual(len(refstudio.made("Ann")), 3)
        fam = [f for f in refstudio.library() if f["root"] == assets.key(self.biscuit)][0]
        self.assertEqual(fam["versions"][-1]["how"], "Face from Wookiee + Place from Wookiee")
        sheet = refstudio.sheet(rid)                                 # the start picture and the four results
        self.assertTrue(sheet.is_file() and sheet.stat().st_size > 1000)
        self.assertEqual(len(refstudio.made("Ann")), 3)              # the sheet itself is not a variant

    def test_a_build_with_nothing_turned_on_is_refused(self):
        with self.assertRaisesRegex(ValueError, "at least one step"):
            refstudio.make(self.comfy, {"base": str(self.biscuit), "kind": "build", "steps": {}, "views": []}, {}, "Ann")

    def test_references_with_one_name_combine_into_one(self):
        assets.update(self.biscuit, "Ann", kind="image", role="Biscuit")
        a = make_picture(self.tmp / "uploads" / "biscuit_a.png")
        b = make_picture(self.tmp / "uploads" / "biscuit_b.png")
        assets.update(a, "Ann", kind="image", role="Biscuit", root=assets.key(a), how="Clothes from Wookiee")
        assets.update(b, "Ann", kind="image", role="Biscuit")
        before = len(refstudio.library())
        out = refstudio.combine(str(self.biscuit), [assets.key(a), assets.key(b)], "Ann")
        self.assertEqual(out["joined"], 2)
        lib = refstudio.library()
        self.assertEqual(len(lib), before - 2)
        fam = [f for f in lib if f["root"] == assets.key(self.biscuit)][0]
        self.assertEqual(len(fam["versions"]), 3)
        self.assertEqual({v["how"] for v in fam["versions"][1:]}, {"Clothes from Wookiee", "Was its own reference"})
        self.assertTrue(a.is_file() and b.is_file())                 # nothing moved or deleted

    def test_several_references_are_deleted_at_once_each_whole_or_not_at_all(self):
        v2 = make_picture(self.tmp / "uploads" / "biscuit_v2.png")
        assets.update(v2, "Ann", kind="image", role="Biscuit", root=assets.key(self.biscuit))
        other = make_picture(self.tmp / "uploads" / "bar.png")
        assets.update(other, "Ann", kind="image", role="The Bar")
        w2 = make_picture(self.tmp / "uploads" / "wookiee_v2.png")
        assets.update(w2, "Ann", kind="image", role="Wookiee", root=assets.key(self.wookiee))
        cr.draft_put({"refs": [{"path": cr.rel_path(w2), "kind": "image", "role": "Wookiee"}]}, owner="Ann")
        out = refstudio.forget_many([assets.key(self.biscuit), assets.key(self.wookiee), assets.key(other)], "Ann")
        self.assertEqual(sorted(out["deleted"]), sorted([assets.key(self.biscuit), assets.key(other)]))
        self.assertEqual([(s["root"], "open draft of Ann" in s["why"]) for s in out["skipped"]],
                         [(assets.key(self.wookiee), True)])
        self.assertFalse(self.biscuit.exists() or v2.exists() or other.exists())
        self.assertTrue(self.wookiee.is_file() and w2.is_file())      # one version in a draft keeps the whole reference
        self.assertEqual(len(list((cr.UPLOADS / refstudio.TRASH).glob("*.png"))), 3)
        out = refstudio.forget_many([assets.key(self.wookiee)], "Bob", see=lambda f: False)
        self.assertEqual((out["deleted"], out["skipped"][0]["why"]), ([], "not all of its pictures are yours"))

    def test_what_a_picture_is_can_be_said(self):
        assets.update(self.biscuit, "Ann", kind="image", role="Sunset", group="place")
        fam = [f for f in refstudio.library() if f["root"] == assets.key(self.biscuit)][0]
        self.assertEqual((fam["group"], fam["said"]), ("place", "place"))

    def test_where_a_picture_is_used(self):
        rec = self.take()
        rec["director"]["refs"] = [{"path": str(self.biscuit), "kind": "image", "role": "Biscuit"}]
        cr.save_run(rec)
        uses = refstudio.uses(assets.key(self.biscuit))
        self.assertEqual([(u["id"], u["version"]) for u in uses], [(rec["id"], "Original")])
        self.assertEqual(refstudio.uses(assets.key(self.wookiee)), [])
