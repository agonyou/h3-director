"""Iterate on a chained film, rewrites that change nothing, and style checks that only fit some shots."""
from unittest import mock

from helpers import cr, director, fidelity

import iterate
import styles
from test_iterate import LoopBase, answers


class Progress(LoopBase):
    def test_judged_on_the_clips_the_round_redid(self):
        h = [{"open": 6, "open_by_clip": {"1": 1, "2": 2, "3": 2, "4": 1}},
             {"open": 7, "clips": [2], "open_by_clip": {"1": 1, "2": 1, "3": 3, "4": 2}}]
        self.assertTrue(iterate.made_progress(h, 7))      # clip 2 got better; 3 and 4 are new rolls of a chain
        h[1]["open_by_clip"]["2"] = 2
        self.assertFalse(iterate.made_progress(h, 7))
        self.assertFalse(iterate.made_progress([{"open": 6}, {"open": 6}], 6))   # old records: the total
        self.assertTrue(iterate.made_progress([{"open": 6}], 6))

    def test_a_rewrite_that_changes_nothing_is_asked_again(self):
        calls = []

        def fix(comfy, target, sections, refs, notes, frames, **k):
            calls.append(notes)
            shot = sections.get("shot", "") + (" Clearer." if len(calls) > 1 else "")
            return {"sections": {**sections, "shot": shot}, "changes": "x"}
        film = self.film_with_finding(clips=1)
        iterate.start(film["id"], "Ann")
        with mock.patch.object(director, "fix_prompt", fix):
            st = self.round(film["id"], answers())
        self.assertEqual(len(calls), 2)
        self.assertIn("changed nothing", calls[1])
        self.assertEqual(st["round"], 1)

    def test_a_chained_clip_past_its_tries_is_fixed_when_an_earlier_clip_is_redone(self):
        film = self.film_with_finding(clips=2)
        for pid in film["parts"]:                          # both clips have the finding
            p = cr.read_run(pid)
            self.assertTrue(any(c["id"] == "s2.action" and c["status"] == "open" for c in p["fidelity"]["checks"]))
        rec = cr.read_run(film["id"])
        rec["chain"] = "director_chain/x"
        cr.save_run(rec)
        iterate.start(film["id"], "Ann")
        rec = cr.read_run(film["id"])
        rec["iterate"]["tries"] = {"2": 3}                 # clip 2 has had its three tries; clip 1 has not
        cr.save_run(rec)
        got = {}

        def redo(comfy, fid, sections, cache, owner, **k):
            got.update(clips=sorted(sections))
            return {"id": "v2", "workflow": "v2"}
        with mock.patch.object(cr, "redo_film_clips", redo):
            st = self.round(film["id"], answers())
        self.assertEqual(got["clips"], [1, 2])             # clip 2 is remade anyway: it gets a fix, not a blind roll
        self.assertEqual(st["history"][-1]["ways"]["2"], iterate.WAYS[3])
        part2 = cr.read_run(film["parts"][1])
        self.assertFalse(any(c.get("owner_call") for c in part2["fidelity"]["checks"]))

    def test_unchained_clip_past_its_tries_still_goes_to_you(self):
        film = self.film_with_finding(clips=2)
        iterate.start(film["id"], "Ann")
        rec = cr.read_run(film["id"])
        rec["iterate"]["tries"] = {"2": 3}
        cr.save_run(rec)
        self.round(film["id"], answers())
        part2 = cr.read_run(film["parts"][1])
        self.assertTrue(any(c.get("owner_call") for c in part2["fidelity"]["checks"]))


class Unchecked(LoopBase):
    def test_a_round_on_a_film_that_was_never_monitored_is_still_checked(self):
        film = self.film_with_finding(clips=1)
        rec = cr.read_run(film["id"])
        rec["monitor"] = False                            # made with the monitor off, checked by hand later
        cr.save_run(rec)
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        self.assertTrue(cr.read_run(st["current"])["monitor"])

    def test_tick_checks_a_rounds_version_nobody_queued_a_check_for(self):
        film = self.film_with_finding(clips=1)
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        v2 = self.render(st["current"])
        v2 = cr.read_run(v2["id"])
        v2.pop("fidelity", None)
        v2["monitor"] = False
        cr.save_run(v2)
        iterate.tick()
        self.assertEqual(cr.read_run(v2["id"])["fidelity"]["status"], "queued")


class StyleChecks(LoopBase):
    def test_a_wide_shot_check_needs_a_wide_shot(self):
        choice = styles.pick("lucas", "action")
        close = [c["want"] for c in styles.look_checks(choice, "A close-up of the Wookie at the bar.")]
        self.assertFalse(any("wide shot" in w or "moving fast" in w for w in close))
        self.assertTrue(any("worn" in w for w in close))
        wide = [c["want"] for c in styles.look_checks(choice, "A wide establishing shot; the Wookie shoves him.")]
        self.assertTrue(any("wide shot" in w for w in wide) and any("moving fast" in w for w in wide))
        self.assertEqual(len(styles.look_checks(choice)), 3)          # no shot given: all of them

    def test_the_checklist_puts_it_on_the_shot_that_asks(self):
        sections = {"shot": "The target video is photorealistic.\n[Shot 1] At 00:00.000, a close-up of <Subject 1>.\n"
                            "[Shot 2] At 00:02.000, a wide shot of the bar.", "subjects": "", "keep": "", "sound": ""}
        out = fidelity.checklist(sections, [], 8, style=styles.pick("lucas", "action"))
        shots = out["shots"] if isinstance(out, dict) else out[0]
        where = {c["want"].split(": ", 1)[1]: c["shot"] for s in shots for c in s["checks"] if c["kind"] == "style"}
        self.assertEqual(where.get("A wide shot shows the scale of the place or a large vehicle"), 2)
        self.assertNotIn("Something is moving fast or physically clashing", where)
