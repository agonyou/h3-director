"""Video management end to end, on synthetic videos: a run's life in ComfyUI, films joining their clips, versions, the
download package, and the monitor's whole loop (rules, review, fix round, re-check, approval) with a fake model."""
import json
import shutil
import time
import zipfile
from unittest import mock

from helpers import Sandbox, make_video, secs_for, fake_session, cr, director, fidelity

L = secs_for(5.9)
GOOD = lambda: make_video("good", L, segments=[("move", 3.0), ("move2", L - 3.0)])


class RunLife(Sandbox):
    def sent(self, rid):
        """Pretend the dispatcher sent it to ComfyUI."""
        rec = cr.read_run(rid)
        rec.update(status="queued", prompt_id="p" + rid[-6:], submitted_at=time.time())
        cr.save_run(rec)
        return rec

    def test_waiting_runs_are_left_alone(self):
        rec = cr.new_waiting_run({"1": {}}, "r", "Ann")
        self.assertEqual(cr.update_run(self.comfy, rec)["status"], "waiting")

    def test_running_then_done_copies_the_outputs(self):
        rec = self.sent(cr.new_waiting_run({"1": {}}, "r", "Ann")["id"])
        self.comfy.queue_running = [[0, rec["prompt_id"]]]
        self.assertEqual(cr.update_run(self.comfy, rec)["status"], "running")
        out = self.tmp / "comfy_out" / "r_00001-audio.mp4"
        out.parent.mkdir()
        shutil.copyfile(GOOD(), out)
        self.comfy.history[rec["prompt_id"]] = {"status": {"completed": True},
                                                "outputs": {"9": {"gifs": [{"fullpath": str(out)}]}}}
        rec = cr.update_run(self.comfy, cr.read_run(rec["id"]))
        self.assertEqual((rec["status"], rec["outputs"]), ("done", ["r_00001-audio.mp4"]))
        self.assertTrue((cr.RUNS / rec["id"] / "r_00001-audio.mp4").is_file())

    def test_comfy_error_is_kept_on_the_run(self):
        rec = self.sent(cr.new_waiting_run({"1": {}}, "r", "Ann")["id"])
        self.comfy.history[rec["prompt_id"]] = {"status": {"status_str": "error", "messages": [
            ["execution_error", {"node_type": "H3", "exception_message": "out of memory"}]]}}
        rec = cr.update_run(self.comfy, rec)
        self.assertEqual(rec["status"], "error")
        self.assertIn("out of memory", rec["error"])

    def test_a_run_comfy_forgot_is_cancelled(self):
        rec = self.sent(cr.new_waiting_run({"1": {}}, "r", "Ann")["id"])
        rec["submitted_at"] = time.time() - 60
        self.assertEqual(cr.update_run(self.comfy, rec)["status"], "cancelled")

    def test_best_video_prefers_the_one_with_sound(self):
        rec = {"id": "x", "outputs": ["a_00001.mp4", "a_00001-audio.mp4", "a.png"]}
        self.assertEqual(cr.best_video(rec).name, "a_00001-audio.mp4")


class Films(Sandbox):
    def test_film_joins_its_clips_in_order(self):
        film = self.film([GOOD(), GOOD(), GOOD()])
        self.assertEqual(film["status"], "done")
        self.assertEqual(film["outputs"], ["film.mp4"])
        import video_rules
        self.assertAlmostEqual(video_rules.probe(cr.RUNS / film["id"] / "film.mp4")["duration"], 3 * L, delta=0.3)

    def test_a_failed_clip_fails_the_film_and_says_which(self):
        film = self.film([GOOD(), GOOD()], stitch=False)
        part = cr.read_run(film["parts"][1])
        part.update(status="error", error="out of memory")
        cr.save_run(part)
        film = cr.update_film(film)
        self.assertEqual(film["status"], "error")
        self.assertIn("Clip 2", film["error"])

    def test_waiting_film_stays_queued(self):
        film = self.film([GOOD(), GOOD()], stitch=False)
        for pid in film["parts"]:
            p = cr.read_run(pid)
            p["status"] = "waiting"
            cr.save_run(p)
        self.assertEqual(cr.update_film(film)["status"], "queued")

    def test_source_of_a_film_clip(self):
        film = self.film([GOOD(), GOOD()])
        src = cr.source_of(film["id"], 2)
        self.assertEqual((src["clip"], src["film"], src["run"]["id"]), (2, film["id"], film["parts"][1]))
        self.assertIn("subjects", src["sections"])          # the shared sections are merged in
        self.assertEqual(cr.source_of(film["parts"][1])["clip"], 2)   # reached from the clip's own run too

    def test_new_version_redoes_only_the_fixed_clips(self):
        film = self.film([GOOD(), GOOD(), GOOD()])
        with mock.patch.object(director, "build_graph", lambda *a, **k: {director.N_NOISE: {"inputs": {"noise_seed": 7}}}):
            v2 = cr.redo_film_clips(self.comfy, film["id"], {2: {"shot": "[Shot 1] <Subject 1> sleeps."}}, {}, "Ann",
                                    recheck={2: [{"id": "s1.action", "kind": "action", "want": "x"}]})
        self.assertIn("_v2_film", v2["id"])
        self.assertEqual(v2["parts"][0], film["parts"][0])
        self.assertEqual(v2["parts"][2], film["parts"][2])
        self.assertNotEqual(v2["parts"][1], film["parts"][1])
        self.assertEqual(cr.read_run(v2["parts"][1])["status"], "waiting")
        self.assertEqual((v2["based_on"], v2["redone_clips"], v2["director"]["version"]), (film["id"], [2], 2))
        self.assertEqual(v2["director"]["clips"][1]["sections"]["shot"], "[Shot 1] <Subject 1> sleeps.")
        self.assertEqual(list(v2["recheck"]), ["2"])
        self.assertEqual(cr.read_run(film["id"])["director"].get("version", 1), 1)   # the old version is untouched

    def test_package_has_everything_to_remake_it(self):
        film = self.film([GOOD(), GOOD()])
        with zipfile.ZipFile(cr.make_package(film["id"])) as z:
            names = z.namelist()
            settings = json.loads(z.read([n for n in names if n.endswith("settings.json")][0]))
        self.assertIn("film.mp4", names)
        self.assertIn("README.txt", names)
        self.assertTrue(any(n.startswith("references/Picture 1") for n in names))
        for k in ("01 part 1", "02 part 2"):
            for f in ("prompt_for_H3.txt", "prompt_plain.txt", "settings.json", "first_frame.png", "last_frame.png"):
                self.assertIn(f"clips/{k}/{f}", names)
        self.assertEqual(settings["fps"], 24)

    def test_take_package(self):
        rec = self.take(GOOD())
        with zipfile.ZipFile(cr.make_package(rec["id"])) as z:
            names = z.namelist()
        self.assertIn("take_00001-audio.mp4", names)
        self.assertIn("prompt_plain.txt", names)


class Monitor(Sandbox):
    """The whole fidelity loop with a fake model: rules first, then the review, the fix round, the re-check."""

    def monitor(self, rid, answer="yes", again=False):
        s = fake_session(answer)
        with mock.patch.object(director, "lm_session", s):
            res = cr.run_monitor(self.comfy, {"id": rid, "again": again})
        return res, s

    def test_clean_take_passes_apart_from_the_owner_checks(self):
        rec = self.take(GOOD())
        res, _ = self.monitor(rec["id"])
        f = cr.read_run(rec["id"])["fidelity"]
        self.assertEqual(f["status"], "done")
        self.assertTrue(all(r["verdict"] == "yes" for r in f["rules"]))
        self.assertEqual(res["verdict"], "unsure")           # sound and music are for the owner's ears
        self.assertEqual({o["id"] for o in f["owner"]}, {"o.sound", "o.music"})

    def test_rule_failure_makes_it_flawed_even_when_the_model_says_yes(self):
        rec = self.take(make_video("short", 4.0))
        res, _ = self.monitor(rec["id"])
        self.assertEqual(res["verdict"], "flawed")
        f = cr.read_run(rec["id"])["fidelity"]
        self.assertEqual([r["id"] for r in f["rules"] if r["status"] == "open"], ["v.length"])

    def test_rules_are_saved_even_when_the_model_cant_run(self):
        rec = self.take(make_video("short", 4.0))
        s = fake_session()

        def broken(*a, **k):
            raise RuntimeError("ComfyUI is rendering")
        with mock.patch.object(director, "lm_session", broken):
            with self.assertRaises(RuntimeError):
                cr.run_monitor(self.comfy, {"id": rec["id"]})
        self.assertTrue(cr.read_run(rec["id"])["fidelity"]["rules"])

    def test_model_findings_block(self):
        rec = self.take(GOOD())
        res, _ = self.monitor(rec["id"], answer=lambda ids: {i: "no" if i == "s2.action" else "yes" for i in ids})
        self.assertEqual(res["verdict"], "flawed")
        f = cr.read_run(rec["id"])["fidelity"]
        hit = [c for c in f["checks"] if c["id"] == "s2.action"][0]
        self.assertEqual(hit["status"], "open")
        self.assertTrue((cr.ROOT / hit["frame_file"]).is_file())     # the evidence frame

    def test_film_review_with_continuity_and_film_rules(self):
        film = self.film([GOOD(), GOOD(), GOOD()])
        res, s = self.monitor(film["id"])
        f = cr.read_run(film["id"])["fidelity"]
        self.assertEqual(f["status"], "done")
        self.assertEqual(sorted(f["continuity"]), ["2", "3"])
        self.assertTrue(f["film_rules"])
        self.assertEqual(set(f["clips"]), {"1", "2", "3"})
        self.assertNotIn("error", f)
        music = [o for p in film["parts"] for o in cr.read_run(p)["fidelity"]["owner"] if o["id"] == "o.music"]
        self.assertEqual(len(music), 1)                       # asked once for the film

    def test_a_clip_that_fails_doesnt_stop_the_others(self):
        film = self.film([GOOD(), GOOD(), GOOD()])
        real = fidelity.review_clip

        def flaky(ask, src):
            if src["clip"] == 2:
                raise RuntimeError("bad answer")
            return real(ask, src)
        with mock.patch.object(fidelity, "review_clip", flaky):
            self.monitor(film["id"])
        f = cr.read_run(film["id"])["fidelity"]
        self.assertIn("clip 2", f["error"])
        self.assertEqual(sorted(f["clips"]), ["1", "3"])
        self.assertIsNone(f["verdict"])                       # not every clip checked: no verdict
        self.assertIn("part of it couldn't be checked", cr.approval_blockers(cr.read_run(film["id"]))[0])

    def test_unchanged_clips_keep_their_review_and_the_owners_calls(self):
        film = self.film([GOOD(), GOOD()])
        self.monitor(film["id"], answer=lambda ids: {i: "no" if i == "s1.action" else "yes" for i in ids})
        part = cr.read_run(film["parts"][0])
        hit = [c for c in part["fidelity"]["checks"] if c["id"] == "s1.action"][0]
        hit["status"] = "dismissed"
        cr.save_run(part)
        _, s = self.monitor(film["id"])                       # check again without "again": nothing re-asked
        checks = [c for c in cr.read_run(film["parts"][0])["fidelity"]["checks"] if c["id"] == "s1.action"]
        self.assertEqual(checks[0]["status"], "dismissed")
        self.assertEqual(len([c for c in s.calls if c[0] == fidelity.CHECK_SYSTEM]), 0)

    def test_fix_round_then_recheck(self):
        film = self.film([GOOD(), GOOD()])
        self.monitor(film["id"], answer=lambda ids: {i: "no" if i == "s2.action" else "yes" for i in ids})
        graph = lambda *a, **k: {director.N_NOISE: {"inputs": {"noise_seed": 7}}}
        fix = lambda comfy, target, sections, refs, notes, frames, **k: {"sections": {**sections, "shot": "[Shot 1] fixed."},
                                                                         "changes": "made the sitting clearer"}
        with mock.patch.object(director, "lm_session", fake_session()), mock.patch.object(director, "build_graph", graph), \
                mock.patch.object(director, "fix_prompt", fix):
            res = cr.run_autofix(self.comfy, {"id": film["id"]}, "Ann")
        v2 = cr.read_run(res["film"])
        self.assertEqual(sorted(v2["recheck"]), ["1", "2"])   # both clips had the finding
        self.assertEqual(v2["values"]["seed"], 7)             # a prompt problem: same seed
        # pressed twice: the second press makes no second version
        self.assertEqual(cr.fix_under_way(film["id"]), {"run": v2["id"], "status": "queued"})
        with mock.patch.object(director, "lm_session", fake_session()), mock.patch.object(director, "build_graph", graph), \
                mock.patch.object(director, "fix_prompt", fix):
            with self.assertRaisesRegex(ValueError, "already has its fix round"):
                cr.run_autofix(self.comfy, {"id": film["id"]}, "Ann")
        self.assertEqual(len([r for r in cr.load_runs(100) if r.get("fixes") == film["id"]]), 1)
        # the new clips "render": give them videos, join, re-check
        for pid in v2["parts"]:
            p = cr.read_run(pid)
            if p["status"] == "waiting":
                shutil.copyfile(GOOD(), cr.RUNS / pid / "new_00001-audio.mp4")
                p.update(status="done", outputs=["new_00001-audio.mp4"])
                cr.save_run(p)
        v2 = cr.update_film(v2)
        self.assertEqual(v2["status"], "done")
        _, s = self.monitor(v2["id"])
        self.assertTrue(any(c[0] == fidelity.RECHECK_SYSTEM for c in s.calls))
        self.assertFalse(any(c[0] == fidelity.CHECK_SYSTEM for c in s.calls))   # a re-check, not a new review
        pf = cr.read_run(v2["parts"][1])["fidelity"]
        self.assertEqual((pf["round"], [c["status"] for c in pf["checks"]]), (2, ["fixed"]))
        # no third automatic round
        with mock.patch.object(director, "lm_session", fake_session()):
            with self.assertRaises(ValueError):
                cr.run_autofix(self.comfy, {"id": v2["id"]}, "Ann")

    def test_one_fix_round_at_a_time(self):
        rec = self.take(GOOD())
        with mock.patch.object(cr, "JOBS", {}):
            jid = cr.add_lm_job("autofix", {"id": rec["id"]}, "Ann")
            self.assertEqual(cr.fix_under_way(rec["id"]), {"job": jid, "status": "waiting"})
            self.assertIsNone(cr.fix_under_way(rec["id"], skip_job=jid))   # the job itself may run
            cr.JOBS[jid]["status"] = "done"
            fixed = self.take(GOOD())
            fixed["fixes"] = rec["id"]
            cr.save_run(fixed)
            self.assertEqual(cr.fix_under_way(rec["id"])["run"], fixed["id"])
            fixed["status"] = "cancelled"                   # a cancelled fix may be tried again
            cr.save_run(fixed)
            self.assertIsNone(cr.fix_under_way(rec["id"]))

    def test_fix_round_leaves_app_problems_alone(self):
        rec = self.take(make_video("big", L, size=(864, 480)))
        self.monitor(rec["id"])
        with mock.patch.object(director, "lm_session", fake_session()):
            with self.assertRaisesRegex(ValueError, "app problem"):
                cr.run_autofix(self.comfy, {"id": rec["id"]}, "Ann")

    def test_render_problems_get_a_new_seed(self):
        rec = self.take(make_video("silent", L, audio="silent"))
        self.monitor(rec["id"])
        seen = {}

        def start(comfy, d, cache, owner=""):
            seen.update(d)
            r = self.take(GOOD())
            return [r]
        fix = lambda comfy, target, sections, refs, notes, frames, **k: {"sections": sections, "changes": ""}
        with mock.patch.object(director, "lm_session", fake_session()), mock.patch.object(director, "fix_prompt", fix), \
                mock.patch.object(cr, "start_director_run", start):
            cr.run_autofix(self.comfy, {"id": rec["id"]}, "Ann")
        self.assertEqual(seen["seed"], "random")


class Approval(Sandbox):
    def test_unchecked_cant_be_approved(self):
        why, _ = cr.approval_blockers(self.take(GOOD()))
        self.assertEqual(why, ["it hasn't been checked against its prompt"])

    def test_unfinished_cant_be_approved(self):
        why, _ = cr.approval_blockers(self.take(GOOD(), status="running"))
        self.assertEqual(why, ["it isn't finished"])

    def test_open_items_block_until_judged(self):
        rec = self.take(GOOD())
        with mock.patch.object(director, "lm_session", fake_session()):
            cr.run_monitor(self.comfy, {"id": rec["id"]})
        rec = cr.read_run(rec["id"])
        why, left = cr.approval_blockers(rec)
        self.assertEqual(len(left), 2)                        # the sound and music checks
        for o in rec["fidelity"]["owner"]:
            o["status"] = "ok"
        cr.save_run(rec)
        self.assertEqual(cr.approval_blockers(cr.read_run(rec["id"])), ([], []))

    def test_film_rules_count_for_approval(self):
        film = self.film([make_video("good", L), make_video("mute", L, audio=None)])
        with mock.patch.object(director, "lm_session", fake_session()):
            cr.run_monitor(self.comfy, {"id": film["id"]})
        film = cr.read_run(film["id"])
        _, left = cr.approval_blockers(film)
        self.assertIn("f.sound", [c["id"] for c in left])
        self.assertEqual(film["fidelity"]["verdict"], "flawed")
