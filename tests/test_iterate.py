"""Iterate: rounds of fixes until clean. The whole loop with a fake language model and fake renders, and every way it
can end, from worst to best (see ITERATING.md)."""
import shutil
from unittest import mock

from helpers import Sandbox, cr, director, fake_session, fidelity, make_video, secs_for

import iterate

L = secs_for(5.9)
GOOD = lambda: make_video("good", L, segments=[("move", 3.0), ("move2", L - 3.0)])
BAD = "s2.action"                                        # the finding every test plants: shot 2's action


def answers(first="no", second="no", recheck="no"):
    """The fake model: the first review finds shot 2 wrong; the second look and the re-checks answer as told."""
    def answer(ids):
        out = {}
        for i in ids:
            if i.startswith("q"):
                out[i] = second
            elif i.startswith("r"):
                out[i] = recheck
            else:
                out[i] = first if i == BAD else "yes"
        return out
    return answer


class LoopBase(Sandbox):
    """The fake renders and fake fix writer (no tests of its own, so other files can build on it)."""
    def setUp(self):
        super().setUp()
        self.notes, self.seeds = [], []
        graph = lambda comfy, refs, prompt, size, seconds, seed, prefix, cache: (
            self.seeds.append(seed) or {director.N_NOISE: {"inputs": {"noise_seed": seed or 1}}})

        def fix(comfy, target, sections, refs, notes, frames, **k):
            self.notes.append(notes)
            return {"sections": {**sections, "shot": sections.get("shot", "") + " Clearer."}, "changes": "made it clearer"}
        self.extra = [mock.patch.object(director, "build_graph", graph), mock.patch.object(director, "fix_prompt", fix)]
        for p in self.extra:
            p.start()

    def tearDown(self):
        for p in reversed(self.extra):
            p.stop()
        super().tearDown()

    # ---- the steps the runner's loop takes
    def monitor(self, rid, answer):
        with mock.patch.object(director, "lm_session", fake_session(answer)):
            cr.run_monitor(self.comfy, {"id": rid})

    def render(self, rid):
        """The new version's clips 'render' (the good video) and the film is joined."""
        rec = cr.read_run(rid)
        for pid in rec.get("parts") or [rid]:
            p = cr.read_run(pid)
            if p["status"] == "waiting":
                shutil.copyfile(GOOD(), cr.RUNS / pid / "new_00001-audio.mp4")
                p.update(status="done", outputs=["new_00001-audio.mp4"])
                cr.save_run(p)
        return cr.update_film(cr.read_run(rid)) if rec.get("kind") == "film" else cr.read_run(rid)

    def round(self, root, answer):
        """tick queues the round; the round runs; returns the iteration state."""
        iterate.tick()
        jobs = [j for j in cr.JOBS.values() if j["kind"] == "iterate" and j["status"] == "waiting"]
        self.assertEqual(len(jobs), 1, "one round queued")
        jobs[0]["status"] = "done"
        with mock.patch.object(director, "lm_session", fake_session(answer)):
            iterate.step(self.comfy, root)
        return cr.read_run(root)["iterate"]

    def film_with_finding(self, clips=2):
        film = self.film([GOOD()] * clips)
        self.monitor(film["id"], answers())
        return film


class Loop(LoopBase):

    # ---- the outcomes, worst to best
    def test_a_version_that_fails_ends_it(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        v2 = cr.read_run(st["current"])
        v2["status"] = "cancelled"
        cr.save_run(v2)
        iterate.tick()
        st = cr.read_run(film["id"])["iterate"]
        self.assertEqual((st["status"], st["outcome"]), ("done", "failed"))

    def test_the_gpu_limit(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann", budget=5)                   # two preview clips need more than 5 min? no: fits
        st = cr.read_run(film["id"])["iterate"]
        st["used_min"] = 4.9
        rec = cr.read_run(film["id"])
        rec["iterate"] = st
        cr.save_run(rec)
        st = self.round(film["id"], answers())
        self.assertEqual(st["outcome"], "budget")
        self.assertEqual(st["round"], 0)                             # nothing was rendered

    def test_tries_three_ways_then_hands_it_to_you(self):
        film = self.film_with_finding(clips=1)
        iterate.start(film["id"], "Ann", rounds=6)
        ways, cur = [], film["id"]
        for n in range(3):
            st = self.round(film["id"], answers())
            self.assertEqual(st["round"], n + 1)
            ways.append(st["history"][-1]["ways"]["1"])
            cur = st["current"]
            self.render(cur)
            self.monitor(cur, answers(recheck="no"))                  # still wrong after each fix
            # the round count goes down by none: make it look like progress so it keeps trying
            rec = cr.read_run(film["id"])
            rec["iterate"]["history"][-2].update(open=99, open_by_clip={"1": 99, "2": 99})
            cr.save_run(rec)
        self.assertEqual(ways, list(iterate.WAYS.values()))         # prompt, then new seed, then simpler shot
        self.assertIn("Simplify this clip", self.notes[-1])
        self.assertIn("different camera angle", self.notes[1])       # 2nd try: shown from another angle
        self.assertNotIn("different camera angle", self.notes[0] + self.notes[2])
        self.assertEqual(self.seeds[0], 7)                           # 1st try: the same seed
        self.assertTrue(self.seeds[1] != 7 and self.seeds[2] != 7)   # 2nd and 3rd: new seeds
        st = self.round(film["id"], answers())                       # a fourth try: no, your call
        self.assertEqual(st["outcome"], "needs_you")
        part = cr.read_run(cr.read_run(cur)["parts"][0])
        left = [c for c in part["fidelity"]["checks"] if c.get("owner_call")]
        self.assertTrue(left and all("Tried 3 ways" in c["note"] for c in left))

    def test_stops_when_a_round_fixes_nothing(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        self.render(st["current"])
        self.monitor(st["current"], answers(recheck="no"))
        st = self.round(film["id"], answers())
        self.assertEqual(st["outcome"], "no_progress")
        self.assertEqual([h["open"] for h in st["history"]], [2, 2])

    def test_stops_after_the_rounds_you_allowed(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann", rounds=1)
        st = self.round(film["id"], answers())
        self.render(st["current"])
        self.monitor(st["current"], answers(recheck="no"))
        rec = cr.read_run(film["id"])
        rec["iterate"]["history"][-2].update(open=99, open_by_clip={"1": 99, "2": 99})
        cr.save_run(rec)
        self.assertEqual(self.round(film["id"], answers())["outcome"], "rounds")

    def test_you_can_stop_it(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        iterate.tick()
        iterate.stop(film["id"])
        st = cr.read_run(film["id"])["iterate"]
        self.assertEqual(st["outcome"], "stopped")
        self.assertFalse([j for j in cr.JOBS.values() if j["kind"] == "iterate" and j["status"] == "waiting"])

    def test_a_second_look_that_doesnt_confirm_hands_it_to_you(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers(second="yes"))
        self.assertEqual((st["outcome"], st["round"]), ("for_you", 0))    # nothing rendered for a doubtful finding
        part = cr.read_run(film["parts"][0])
        c = [c for c in part["fidelity"]["checks"] if c["id"] == BAD][0]
        self.assertEqual(c["status"], "ask")
        self.assertIn("second look", c["note"])

    def test_fixed_in_one_round(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        v2 = cr.read_run(st["current"])
        self.assertEqual((v2["iteration"], v2["redone_clips"]), (film["id"], [1, 2]))   # both clips in ONE version
        self.assertEqual(self.seeds[-2:], [7, 7])                    # first try: same seed, a rewritten prompt
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="yes"))
        st = self.round(film["id"], answers())
        self.assertEqual(st["outcome"], "for_you")                   # clean but for the sound and music checks
        self.assertEqual([h["open"] for h in st["history"]], [2, 0])

    def test_clean(self):
        film = self.film_with_finding(clips=1)
        part = cr.read_run(film["parts"][0])                         # the owner already checked the sound and music
        for c in part["fidelity"]["owner"]:
            c["status"] = "ok"
        cr.save_run(part)
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        self.render(st["current"])
        self.monitor(st["current"], answers(recheck="yes"))
        new_part = cr.read_run(cr.read_run(st["current"])["parts"][0])
        for c in new_part["fidelity"]["owner"]:
            c["status"] = "ok"
        cr.save_run(new_part)
        self.assertEqual(self.round(film["id"], answers())["outcome"], "clean")

    # ---- the rules around it
    def test_a_take_iterates_too(self):
        rec = self.take(GOOD())
        self.monitor(rec["id"], answers())
        iterate.start(rec["id"], "Ann")
        st = self.round(rec["id"], answers())
        new = cr.read_run(st["current"])
        self.assertEqual((new["iteration"], new["fixes"], st["round"]), (rec["id"], rec["id"], 1))

    def test_a_rewrite_that_changes_nothing_gets_a_new_seed(self):
        film = self.film_with_finding(clips=1)
        iterate.start(film["id"], "Ann")
        same = lambda comfy, target, sections, refs, notes, frames, **k: {"sections": dict(sections), "changes": ""}
        with mock.patch.object(director, "fix_prompt", same):
            self.round(film["id"], answers())
        self.assertNotEqual(self.seeds[-1], 7)                       # else the same prompt renders the same clip

    def test_only_the_newest_version_and_once(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        with self.assertRaisesRegex(ValueError, "already iterating"):
            iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        self.assertEqual(cr.newest_version(film["id"]), st["current"])
        self.assertEqual(iterate.running_on(st["current"]), film["id"])
        iterate.stop(film["id"])
        with self.assertRaisesRegex(ValueError, "newer version"):
            iterate.start(film["id"], "Ann")

    def test_a_check_lost_in_a_restart_is_run_again(self):
        film = self.film_with_finding()
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        v2 = self.render(st["current"])
        v2["fidelity"] = {"status": "error", "error": "The check was lost when the runner restarted."}
        cr.save_run(v2)
        iterate.tick()
        self.assertEqual(cr.read_run(v2["id"])["fidelity"]["status"], "queued")
        self.assertEqual(cr.read_run(film["id"])["iterate"]["status"], "running")

    def test_rounds_reach_the_running_directors_queue(self):
        """Run as a script (python comfy_runner.py ui), the runner is __main__: iterate must queue into ITS job list."""
        import subprocess, sys
        code = ("import runpy, sys; sys.argv = ['comfy_runner.py', 'list']; "
                "g = runpy.run_path('comfy_runner.py', run_name='__main__'); import iterate; "
                "print('SAME' if iterate.cr().JOBS is g['JOBS'] else 'COPY')")
        out = subprocess.run([sys.executable, "-c", code], cwd=cr.ROOT, capture_output=True, text=True).stdout
        self.assertTrue(out.strip().endswith("SAME"), out[-300:])

    def test_a_manual_fix_builds_on_the_newest_version(self):
        film = self.film_with_finding()
        v2 = cr.redo_film_clip(self.comfy, film["id"], 1, {"shot": "[Shot 1] new"}, {}, "Ann")
        v3 = cr.redo_film_clip(self.comfy, cr.newest_version(film["id"]), 2, {"shot": "[Shot 1] newer"}, {}, "Ann")
        self.assertEqual(v3["based_on"], v2["id"])
        self.assertEqual(v3["parts"][0], v2["parts"][0])              # clip 1's fix is kept in v3
        self.assertNotEqual(v3["parts"][1], film["parts"][1])
