"""Films render as one Geiru chain (roycho87's Geiru Context Suite): each clip continues from the one before."""
import json
import pathlib
import subprocess

from helpers import Sandbox, make_video, FFMPEG, cr, director


def clips(n, cut_at=None):
    return [{"title": f"c{i + 1}", "seconds": 8, "cut": (i + 1) == cut_at,
             "sections": {"summary": "[reference generation] a", "keep": "", "sound": "",
                          "shot": f"[Shot 1] At 00:00.000, <Picture 1> walks, part {i + 1}."}} for i in range(n)]


class ChainTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.comfy.upload = lambda p: pathlib.Path(p).name

    def start(self, n=3, cut_at=None, **extra):
        return cr.start_film(self.comfy, {"name": "f", "refs": self.refs(), "clips": clips(n, cut_at),
                                          "shared": {"subjects": "", "music": ""}, "size": "preview", "seed": 5,
                                          **extra}, {})

    def graph(self, rid):
        return json.loads((cr.RUNS / rid / "graph_api.json").read_text(encoding="utf8"))

    def test_chain_lengths_stay_on_the_audio_grid(self):
        for s in (5, 6, 8, 10, 12, 14, 20):
            n = director.chain_length(s)
            self.assertIn(n, director.CHAIN_LENGTHS)
            self.assertEqual((n - 5) % 17, 0)
            self.assertEqual(n % 3, 0)
        self.assertEqual(director.chain_length(8), 192)

    def test_each_clip_continues_from_the_one_before(self):
        film = self.start(3)
        folder = film["chain"]
        self.assertTrue(folder.startswith(director.CHAIN_ROOT + "/"))
        for k, rid in enumerate(film["parts"], 1):
            g = self.graph(rid)
            self.assertEqual(g["2021"]["inputs"]["clip_index"], k - 1)           # load the clip before
            self.assertEqual(g["2021"]["inputs"]["latent_path"], folder)
            self.assertEqual(g["2022"]["inputs"]["clip_index"], k)               # save this one for the next
            self.assertEqual(g["2022"]["inputs"]["filename_prefix"], f"{folder}/clip")
            self.assertEqual(g["3010"]["inputs"]["shot_number"], k)
            self.assertEqual(g["3020"]["inputs"]["source_clip"], 1)              # keystone: clip 1
            self.assertTrue(g["3001"]["inputs"]["degradation_protection"])
            self.assertEqual(g["121"]["inputs"]["model"], ["3024", 0])          # guider through Keystone Attention
            self.assertEqual(g["124"]["inputs"]["latent_image"], ["3020", 0])   # sampler starts from the held latent
            self.assertIn(g[director.N_R2V]["inputs"]["length"], director.CHAIN_LENGTHS)
            run = cr.read_run(rid)
            self.assertEqual(run["chain"]["after"], film["parts"][k - 2] if k > 1 else None)
            self.assertEqual(run["values"]["frames"], 192)

    def test_a_new_scene_gets_its_own_keystone(self):
        film = self.start(4, cut_at=3)
        g2, g3, g4 = (self.graph(r) for r in film["parts"][1:])
        self.assertEqual(g2["3020"]["inputs"]["source_clip"], 1)
        self.assertFalse(g3["3001"]["inputs"]["degradation_protection"])         # off on the cut itself
        self.assertEqual(g3["3020"]["inputs"]["source_clip"], 3)
        self.assertTrue(g4["3001"]["inputs"]["degradation_protection"])
        self.assertEqual(g4["3020"]["inputs"]["source_clip"], 3)

    def test_a_film_can_still_be_separate_clips(self):
        film = self.start(2, chain=False)
        self.assertIsNone(film["chain"])
        self.assertNotIn("2021", self.graph(film["parts"][1]))

    def test_redoing_a_clip_remakes_every_clip_after_it(self):
        film = self.start(3)
        for rid in film["parts"]:
            r = cr.read_run(rid)
            r["status"] = "done"
            cr.save_run(r)
        old = cr.COMFY_DIR / "output" / film["chain"]
        old.mkdir(parents=True)
        for k in (1, 2, 3):
            (old / f"clip_{k:05d}.safetensors").write_bytes(b"x%d" % k)
        v2 = cr.redo_film_clips(self.comfy, film["id"], {2: {"shot": "[Shot 1] At 00:00.000, <Picture 1> sits."}}, {}, "Ann")
        self.assertEqual(v2["parts"][0], film["parts"][0])                        # clip 1 reused
        self.assertNotIn(v2["parts"][1], film["parts"])
        self.assertNotIn(v2["parts"][2], film["parts"])                           # clip 3 continues from the new 2
        self.assertEqual(v2["remade_after"], [3])
        new = cr.COMFY_DIR / "output" / v2["chain"]
        self.assertEqual((new / "clip_00001.safetensors").read_bytes(), b"x1")    # clip 1's latent carried over
        self.assertFalse((new / "clip_00002.safetensors").exists())
        self.assertEqual(cr.read_run(v2["parts"][2])["chain"]["after"], v2["parts"][1])
        self.assertEqual(cr.read_run(v2["parts"][1])["chain"]["after"], film["parts"][0])
        self.assertIn("sits", (cr.RUNS / v2["parts"][1] / "prompt.txt").read_text(encoding="utf8"))

    def test_a_clip_whose_previous_clip_failed_is_not_made(self):
        film = self.start(2)
        first = cr.read_run(film["parts"][0])
        first.update(status="error", error="boom")
        cr.save_run(first)
        cr._submit(self.comfy, film["parts"][1])
        second = cr.read_run(film["parts"][1])
        self.assertEqual(second["status"], "cancelled")
        self.assertEqual(self.comfy.sent, [])

    def test_joining_plays_each_overlap_once(self):
        a, b, c = (make_video(n, 192 / 24) for n in ("ca", "cb", "cc"))
        cuts = cr.chain_cuts([192, 192, 192])
        self.assertEqual(cuts, [(0, 175), (22, 153), (22, 170)])
        dst = self.tmp / "joined.mp4"
        cr.stitch([a, b, c], dst, "preview", cuts)
        out = subprocess.run([FFMPEG, "-hide_banner", "-i", str(dst), "-map", "0:v", "-f", "null", "-"],
                             capture_output=True, text=True).stderr
        frames = int(out.rsplit("frame=", 1)[1].split()[0])
        self.assertEqual(frames, 175 + 153 + 170)
