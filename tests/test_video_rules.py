"""The review rules (video_rules.py) on synthetic videos: each rule passes a good clip and catches the fault it is for."""
import unittest

from helpers import Sandbox, make_video, secs_for, cr, vr

L = secs_for(5.9)                         # 5.875 s: what H3 makes of 5.9 s


def by_id(rules):
    return {r["id"]: r for r in rules}


class ClipRules(Sandbox):
    def src(self, video, seconds=5.9, shot=None, sound="Birds.", music="", size="preview"):
        rec = self.take(video, seconds)
        s = {**self.sections(), "sound": sound, "music": music}
        if shot is not None:
            s["shot"] = shot
        return {"video": video and cr.best_video(cr.read_run(rec["id"])), "run": rec, "seconds": seconds, "size": size,
                "sections": s, "refs": self.refs(), "clip": None}

    def test_good_clip_passes_every_rule(self):
        v = make_video("good", L, segments=[("move", 3.0), ("move2", L - 3.0)])
        r = by_id(vr.clip_rules(self.src(v)))
        self.assertEqual(set(r), {"v.file", "v.length", "v.size", "v.fps", "v.sound", "v.black", "v.frozen", "v.cuts"})
        for rule in r.values():
            self.assertEqual(rule["verdict"], "yes", rule)
            self.assertEqual(rule["status"], "", rule)

    def test_missing_file_is_one_finding(self):
        r = vr.clip_rules(self.src(None))
        self.assertEqual([x["id"] for x in r], ["v.file"])
        self.assertEqual(r[0]["status"], "open")
        self.assertEqual(r[0]["fix"], "pipeline")

    def test_wrong_length(self):
        r = by_id(vr.clip_rules(self.src(make_video("short", 4.0))))
        self.assertEqual(r["v.length"]["status"], "open")
        self.assertIn("4.0", r["v.length"]["seen"])
        self.assertEqual(r["v.length"]["fix"], "pipeline")

    def test_length_within_tolerance_passes(self):
        r = by_id(vr.clip_rules(self.src(make_video("nearly", L + 0.125))))
        self.assertEqual(r["v.length"]["verdict"], "yes")

    def test_chained_clip_goes_by_the_frames_it_was_built_with(self):
        # 5 s is 124 frames as a single take, but 141 in a chain: the run remembers which
        src = self.src(make_video("chained", L), seconds=5)
        self.assertEqual(by_id(vr.clip_rules(src))["v.length"]["status"], "open")
        src["run"] = {**src["run"], "values": {**(src["run"].get("values") or {}), "frames": 141}}
        self.assertEqual(by_id(vr.clip_rules(src))["v.length"]["verdict"], "yes")

    def test_wrong_size(self):
        r = by_id(vr.clip_rules(self.src(make_video("big", L, size=(864, 480)))))
        self.assertEqual(r["v.size"]["status"], "open")
        self.assertIn("864×480", r["v.size"]["seen"])
        r = by_id(vr.clip_rules(self.src(make_video("big", L, size=(864, 480)), size="full")))
        self.assertEqual(r["v.size"]["verdict"], "yes")

    def test_wrong_frame_rate(self):
        r = by_id(vr.clip_rules(self.src(make_video("fps30", L, fps=30))))
        self.assertEqual(r["v.fps"]["status"], "open")

    def test_no_sound_track_when_the_prompt_has_sound(self):
        r = by_id(vr.clip_rules(self.src(make_video("mute", L, audio=None))))
        self.assertEqual(r["v.sound"]["status"], "open")
        self.assertEqual(r["v.sound"]["fix"], "render")

    def test_silent_sound_track(self):
        r = by_id(vr.clip_rules(self.src(make_video("silent", L, audio="silent"))))
        self.assertEqual(r["v.sound"]["status"], "open")
        self.assertIn("silent", r["v.sound"]["seen"])

    def test_no_sound_rule_when_the_prompt_asks_for_none(self):
        r = by_id(vr.clip_rules(self.src(make_video("mute", L, audio=None), sound="", music="None")))
        self.assertNotIn("v.sound", r)

    def test_black_stretch_is_a_finding_with_a_frame(self):
        v = make_video("black", L, segments=[("move", 2.0), ("black", 1.5), ("move", L - 3.5)])
        r = by_id(vr.clip_rules(self.src(v, shot="[Shot 1] <Subject 1> runs.")))
        self.assertEqual(r["v.black"]["status"], "open")
        self.assertIn("2.0 s to 3.5 s", r["v.black"]["seen"])
        self.assertTrue((cr.ROOT / r["v.black"]["frame_file"]).is_file())

    def test_black_the_shot_asks_for_goes_to_the_owner(self):
        v = make_video("black", L, segments=[("move", 2.0), ("black", 1.5), ("move", L - 3.5)])
        r = by_id(vr.clip_rules(self.src(v, shot="[Shot 1] <Subject 1> runs, then the picture fades to black.")))
        self.assertEqual(r["v.black"]["status"], "ask")

    def test_frozen_stretch(self):
        v = make_video("still", L, segments=[("move", 2.0), ("still", 2.5), ("move", L - 4.5)])
        r = by_id(vr.clip_rules(self.src(v, shot="[Shot 1] <Subject 1> runs around.")))
        self.assertEqual(r["v.frozen"]["status"], "open")
        self.assertEqual(r["v.frozen"]["fix"], "prompt")

    def test_stillness_the_shot_asks_for_goes_to_the_owner(self):
        v = make_video("still", L, segments=[("move", 2.0), ("still", 2.5), ("move", L - 4.5)])
        r = by_id(vr.clip_rules(self.src(v, shot="[Shot 1] <Subject 1> holds perfectly still.")))
        self.assertEqual(r["v.frozen"]["status"], "ask")

    def test_missing_cut_goes_to_the_owner(self):
        v = make_video("oneshot", L)                       # no cut at all, but the prompt changes shot at 3.0 s
        r = by_id(vr.clip_rules(self.src(v)))
        self.assertEqual(r["v.cuts"]["status"], "ask")
        self.assertIn("3.0 s", r["v.cuts"]["seen"])

    def test_cut_too_far_from_the_stated_time(self):
        v = make_video("latecut", L, segments=[("move", 4.5), ("move2", L - 4.5)])
        r = by_id(vr.clip_rules(self.src(v)))
        self.assertEqual(r["v.cuts"]["status"], "ask")

    def test_untimed_single_shot_has_no_cut_rule(self):
        r = by_id(vr.clip_rules(self.src(make_video("oneshot", L), shot="<Subject 1> walks.")))
        self.assertNotIn("v.cuts", r)


class Carry(unittest.TestCase):
    def rule(self, verdict, status, fix="prompt", rid="v.frozen"):
        return {"id": rid, "verdict": verdict, "status": status, "fix": fix}

    def test_owner_call_survives_a_new_measurement(self):
        new = vr.carry([self.rule("no", "open")], [{**self.rule("no", "dismissed"), "note": "meant to"}])
        self.assertEqual(new[0]["status"], "dismissed")
        self.assertEqual(new[0]["note"], "meant to")

    def test_owner_call_is_dropped_when_the_result_changes(self):
        new = vr.carry([self.rule("no", "open")], [self.rule("yes", "ok")])
        self.assertEqual(new[0]["status"], "open")

    def test_failing_then_passing_is_fixed(self):
        new = vr.carry([self.rule("yes", "")], [self.rule("no", "open")])
        self.assertEqual(new[0]["status"], "fixed")

    def test_still_failing_after_the_fix_round_is_escalated(self):
        new = vr.carry([self.rule("no", "open")], [], fixed_round=True)
        self.assertEqual(new[0]["status"], "escalated")

    def test_app_problems_are_never_escalated(self):
        new = vr.carry([self.rule("no", "open", fix="pipeline", rid="v.size")], [], fixed_round=True)
        self.assertEqual(new[0]["status"], "open")


class FilmRules(Sandbox):
    def srcs(self, film):
        return [cr.source_of(film["id"], k) for k in range(1, len(film["parts"]) + 1)]

    def test_joined_film_passes(self):
        v = make_video("good", L, segments=[("move", 3.0), ("move2", L - 3.0)])
        film = self.film([v, v])
        self.assertEqual(film["status"], "done")
        r = by_id(vr.film_rules(film, self.srcs(film)))
        for rule in r.values():
            self.assertEqual(rule["verdict"], "yes", rule)
        self.assertEqual(set(r), {"f.clips", "f.file", "f.length", "f.size", "f.sound", "f.joins"})

    def test_join_that_drops_the_sound_is_caught(self):
        # one clip without a sound track makes the join fall back to pictures only: every clip loses its sound
        film = self.film([make_video("good", L), make_video("mute", L, audio=None)])
        self.assertEqual(film["status"], "done")
        r = by_id(vr.film_rules(film, self.srcs(film)))
        self.assertEqual(r["f.sound"]["status"], "open")
        self.assertIn("clip", r["f.sound"]["seen"])

    def test_clip_without_video(self):
        film = self.film([make_video("good", L), None], stitch=False)
        r = by_id(vr.film_rules(film, self.srcs(film)))
        self.assertEqual(r["f.clips"]["status"], "open")
        self.assertIn("2", r["f.clips"]["seen"])

    def test_film_shorter_than_its_clips(self):
        film = self.film([make_video("good", L), make_video("good", L)])
        import shutil
        shutil.copyfile(make_video("good", L), cr.RUNS / film["id"] / film["outputs"][0])   # one clip's worth
        r = by_id(vr.film_rules(film, self.srcs(film)))
        self.assertEqual(r["f.length"]["status"], "open")

    def test_chained_film_counts_each_overlap_once(self):
        # a chained film's clips overlap (22 frames at a head, 17 at a tail), so the film is shorter than their sum
        film = self.film([make_video("good", L), make_video("good", L)])
        film["chain"] = "chain/folder"
        kept = sum(k for _, k in cr.chain_cuts([141, 141])) / 24
        import shutil
        shutil.copyfile(make_video("joined", kept), cr.RUNS / film["id"] / film["outputs"][0])
        r = by_id(vr.film_rules(film, self.srcs(film)))
        self.assertEqual(r["f.length"]["verdict"], "yes", r["f.length"])
        self.assertIn("overlap", r["f.length"]["want"])

    def test_black_gap_at_a_join(self):
        a = make_video("endblack", L, segments=[("move", L - 0.6), ("black", 0.6)])
        b = make_video("good", L)
        film = self.film([a, b])
        r = by_id(vr.film_rules(film, self.srcs(film)))
        self.assertEqual(r["f.joins"]["status"], "open")


if __name__ == "__main__":
    unittest.main()
