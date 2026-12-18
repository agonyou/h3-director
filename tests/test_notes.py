"""Notes of your own: a problem a person saw in a clip becomes a finding they agree with, the fix round and Iterate act
on it, and the re-check of the fixed version asks whether it is gone."""
from unittest import mock

from helpers import cr, director, fake_session, fidelity

import iterate
from test_iterate import GOOD, LoopBase, answers

CLEAN = answers(first="yes")                 # the monitor finds nothing
SAID = "Biscuit slides down the ramp instead of walking"


class Notes(LoopBase):
    def clean_film(self, clips=2):
        film = self.film([GOOD()] * clips)
        self.monitor(film["id"], CLEAN)
        return film

    def fix(self, rid, answer=CLEAN):
        with mock.patch.object(director, "lm_session", fake_session(answer)):
            return cr.run_autofix(self.comfy, {"id": rid}, "Ann")

    def note_of(self, part_id):
        return [c for c in cr.read_run(part_id)["fidelity"]["checks"] if c.get("kind") == "human"]

    def test_a_note_is_a_finding_the_fix_round_acts_on(self):
        film = self.clean_film()
        item = cr.add_note(film["id"], 2, SAID, "Ann")
        self.assertEqual((item["status"], item["by"], item["said"]), ("agreed", "Ann", SAID))
        self.assertEqual(cr.read_run(film["id"])["fidelity"]["verdict"], "flawed")
        self.assertIn(item["id"], [c["id"] for c in cr.approval_blockers(cr.read_run(film["id"]))[1]])
        res = self.fix(film["id"])
        self.assertIn(SAID, self.notes[-1])
        v2 = cr.read_run(res["film"])
        self.assertEqual(v2["redone_clips"], [2])                  # only the clip the note is on
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="yes"))
        [c] = self.note_of(v2["parts"][1])
        self.assertEqual((c["status"], c["said"], c["by"]), ("fixed", SAID, "Ann"))

    def test_a_note_still_wrong_after_the_fix_says_what_the_frames_show(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, SAID, "Ann")
        v2 = cr.read_run(self.fix(film["id"])["film"])
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="no"))
        [c] = self.note_of(v2["parts"][0])
        self.assertEqual(c["status"], "escalated")
        self.assertIn(SAID, fidelity.fix_note(c))
        self.assertIn("After the last fix", fidelity.fix_note(c))

    def test_a_note_on_a_clip_that_had_its_fix_round_is_still_fixed(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, SAID, "Ann")
        v2 = cr.read_run(self.fix(film["id"])["film"])
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="yes"))             # round 2 now: the monitor's own findings stop here
        cr.add_note(v2["id"], 1, "the wrong person walks into the bar", "Ann")
        v3 = cr.read_run(self.fix(v2["id"])["film"])
        self.assertEqual(v3["redone_clips"], [1])
        self.assertIn("the wrong person walks into the bar", self.notes[-1])
        self.assertNotIn(SAID, self.notes[-1])                     # the fixed one isn't sent again

    def round_two(self):
        """A one-clip film whose clip has had its fix round, with one finding of the monitor's still wrong."""
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, SAID, "Ann")
        v2 = cr.read_run(self.fix(film["id"])["film"])
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="yes"))
        part = cr.read_run(v2["parts"][0])
        self.assertEqual(part["fidelity"]["round"], 2)
        part["fidelity"]["checks"].append({"id": "c9", "kind": "action", "status": "escalated", "verdict": "no",
                                           "want": "the dog jumps over the fence", "seen": "the dog sits"})
        cr.save_run(part)
        return v2, part

    def test_after_its_round_a_finding_is_fixed_again_once_you_agree(self):
        v2, part = self.round_two()
        with self.assertRaisesRegex(ValueError, "Try the fix again"):        # still wrong: yours to decide, not automatic
            self.fix(v2["id"])
        part["fidelity"]["checks"][-1]["status"] = "agreed"                  # "Try the fix again" / "Agree" on the page
        cr.save_run(part)
        v3 = cr.read_run(self.fix(v2["id"])["film"])
        self.assertEqual(v3["redone_clips"], [1])
        self.assertIn("the dog jumps over the fence", self.notes[-1])

    def test_a_continuity_finding_is_fixed_whatever_round_its_clip_is_in(self):
        v2, part = self.round_two()
        rec = cr.read_run(v2["id"])
        rec["fidelity"]["continuity"] = {"1": [{"id": "k1", "kind": "continuity", "status": "open", "verdict": "no",
                                                "want": "the same red coat as in the clip before", "seen": "a blue coat"}]}
        cr.save_run(rec)
        v3 = cr.read_run(self.fix(v2["id"])["film"])
        self.assertEqual(v3["redone_clips"], [1])
        self.assertIn("the same red coat", self.notes[-1])

    def test_checking_again_keeps_your_notes(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, SAID, "Ann")
        with mock.patch.object(director, "lm_session", fake_session(CLEAN)):
            cr.run_monitor(self.comfy, {"id": film["id"], "again": True})
        [c] = self.note_of(film["parts"][0])
        self.assertEqual((c["status"], c["said"]), ("agreed", SAID))

    def test_iterate_trusts_a_note_without_a_second_look(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, SAID, "Ann")
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers(second="yes"))         # a second look would have doubted it
        self.assertEqual(st["round"], 1)
        self.assertIn(SAID, self.notes[-1])

    def test_a_note_still_wrong_after_a_round_is_tried_again_without_a_second_look(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, SAID, "Ann")
        iterate.start(film["id"], "Ann")
        st = self.round(film["id"], answers())
        self.render(st["current"])
        self.monitor(st["current"], answers(recheck="no"))           # escalated now
        rec = cr.read_run(film["id"])
        rec["iterate"]["history"][-2].update(open=99, open_by_clip={"1": 99})                  # count it as progress, so it keeps going
        cr.save_run(rec)
        st = self.round(film["id"], answers(second="yes"))         # a second look would have doubted it
        self.assertEqual(st["round"], 2)

    def test_a_take_takes_notes_too_and_ids_dont_clash(self):
        rec = self.take(GOOD())
        self.monitor(rec["id"], CLEAN)
        a = cr.add_note(rec["id"], 0, "one", "Ann")
        b = cr.add_note(rec["id"], 0, "two", "Ann")
        self.assertEqual((a["id"], b["id"]), ("h1", "h2"))

    def test_what_you_liked_blocks_nothing_and_is_kept_in_every_rewrite(self):
        film = self.clean_film()
        cr.add_note(film["id"], 2, "the slow push-in on the door", "Ann", liked=True)
        self.assertNotEqual(cr.read_run(film["id"])["fidelity"]["verdict"], "flawed")
        with self.assertRaisesRegex(ValueError, "Nothing to fix"):     # liking something is no reason to render
            self.fix(film["id"])
        cr.add_note(film["id"], 2, SAID, "Ann")
        v2 = cr.read_run(self.fix(film["id"])["film"])
        self.assertIn("What the user liked in this clip (keep it as it is):\n- the slow push-in on the door", self.notes[-1])
        self.assertNotIn("reports a problem: the slow push-in", self.notes[-1])
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="yes"))
        liked = [c for c in self.note_of(v2["parts"][1]) if c.get("liked")]
        self.assertEqual([(c["status"], c["said"]) for c in liked], [("ok", "the slow push-in on the door")])

    def test_a_fix_that_lost_what_you_liked_asks_you(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, "the slow push-in on the door", "Ann", liked=True)
        cr.add_note(film["id"], 1, SAID, "Ann")
        v2 = cr.read_run(self.fix(film["id"])["film"])
        self.render(v2["id"])
        self.monitor(v2["id"], answers(recheck="no"))
        [liked] = [c for c in self.note_of(v2["parts"][0]) if c.get("liked")]
        self.assertEqual(liked["status"], "ask")                       # yours to look at, never a blocking finding
        self.assertIn("lost", liked["note"])

    def test_iterate_keeps_what_you_liked(self):
        film = self.clean_film(clips=1)
        cr.add_note(film["id"], 1, "the slow push-in on the door", "Ann", liked=True)
        cr.add_note(film["id"], 1, SAID, "Ann")
        iterate.start(film["id"], "Ann")
        self.round(film["id"], answers())
        self.assertIn("keep it as it is):\n- the slow push-in on the door", self.notes[-1])

    def test_what_a_note_needs(self):
        film = self.clean_film(clips=1)
        with self.assertRaisesRegex(ValueError, "Write what"):
            cr.add_note(film["id"], 1, "  ", "Ann")
        with self.assertRaisesRegex(ValueError, "which clip"):
            cr.add_note(film["id"], 3, SAID, "Ann")
