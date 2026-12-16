"""The fidelity monitor's checklist and bar (fidelity.py), with no language model."""
import unittest
from unittest import mock

from helpers import Sandbox, SUBJECTS, KEEP, fidelity, director, cr


class Checklist(unittest.TestCase):
    def test_shots_with_times(self):
        s = fidelity.shots_of("[Shot 1] At 00:00.000, a.\n[Shot 2] At 00:04.500, b.", 8)
        self.assertEqual([(n, a, b) for n, a, b, _ in s], [(1, 0.0, 4.5), (2, 4.5, 8.0)])

    def test_shots_without_times_split_evenly(self):
        s = fidelity.shots_of("[Shot 1] a. [Shot 2] b.", 8)
        self.assertEqual([(a, b) for _, a, b, _ in s], [(0.0, 4.0), (4.0, 8.0)])

    def test_untagged_text_is_one_shot(self):
        self.assertEqual(fidelity.shots_of("A dog runs.", 6), [(1, 0.0, 6.0, "A dog runs.")])

    def sections(self, shot):
        return {"subjects": SUBJECTS + "\n<Subject 2> is the setting: a sunny yard, from <Picture 2>.",
                "keep": KEEP + "\n<Subject 2>: fully_preserved", "shot": shot, "sound": 'Birds. <Subject 1> <d>Woof!</d>',
                "music": "Soft piano."}

    def refs(self):
        return [{"path": "a.png", "kind": "image", "role": "Rex"}, {"path": "b.png", "kind": "image", "role": "yard"}]

    def test_look_checks_only_for_kept_subjects_named_in_the_shot(self):
        shots, owner, _ = fidelity.checklist(self.sections("[Shot 1] <Subject 1> runs.\n[Shot 2] The yard is empty."),
                                             self.refs(), 6)
        ids = [c["id"] for s in shots for c in s["checks"]]
        self.assertIn("s1.look1", ids)
        self.assertNotIn("s2.look1", ids)            # not in shot 2
        self.assertFalse(any("look2" in i for i in ids))   # the setting has no look check

    def test_owner_checks_for_what_frames_cant_show(self):
        _, owner, _ = fidelity.checklist(self.sections("[Shot 1] <Subject 1> runs."), self.refs(), 6)
        ids = [o["id"] for o in owner]
        self.assertEqual(ids, ["o.say1", "o.sound", "o.music"])
        self.assertIn("Woof!", owner[0]["want"])

    def test_music_is_asked_once_per_film(self):
        _, owner, _ = fidelity.checklist(self.sections("[Shot 1] <Subject 1> runs."), self.refs(), 6, music=False)
        self.assertNotIn("o.music", [o["id"] for o in owner])

    def test_prompt_hash_follows_the_prompt(self):
        a = self.sections("[Shot 1] x.")
        self.assertEqual(fidelity.prompt_hash(a), fidelity.prompt_hash(dict(a)))
        self.assertNotEqual(fidelity.prompt_hash(a), fidelity.prompt_hash({**a, "shot": "[Shot 1] y."}))


class Bar(unittest.TestCase):
    """No frame, no finding: what makes an answer a blocking finding."""
    checks = [{"id": "s1.action", "kind": "action", "want": "x"}, {"id": "s1.look1", "kind": "look", "want": "y"},
              {"id": "s1.clean", "kind": "artefacts", "want": "z"}]

    def answers(self, *rows):
        return {r["id"]: r for r in fidelity._answers({"checks": list(rows)}, self.checks, [])}

    def test_no_with_evidence_is_a_finding(self):
        a = self.answers({"id": "s1.action", "verdict": "no", "seen": "The dog is lying down asleep."})
        self.assertEqual(a["s1.action"]["status"], "open")

    def test_no_without_evidence_goes_to_the_owner(self):
        a = self.answers({"id": "s1.action", "verdict": "no", "seen": ""})
        self.assertEqual((a["s1.action"]["verdict"], a["s1.action"]["status"]), ("unclear", "ask"))

    def test_subject_not_in_frame_is_not_a_look_finding(self):
        a = self.answers({"id": "s1.look1", "verdict": "no", "seen": "Rex is not visible in any frame provided."})
        self.assertEqual(a["s1.look1"]["status"], "ask")

    def test_unclear_artefacts_are_not_asked(self):
        a = self.answers({"id": "s1.clean", "verdict": "unclear", "seen": ""})
        self.assertEqual(a["s1.clean"]["status"], "")

    def test_missing_answers_are_unclear(self):
        a = self.answers()
        self.assertEqual({v["verdict"] for v in a.values()}, {"unclear"})

    def test_unreadable_answer_says_so(self):
        out = fidelity._answers({"checks": [], "_unreadable": True}, self.checks, [])
        self.assertIn("unreadable", out[0]["seen"])

    def test_ask_retries_once_then_gives_up_gracefully(self):
        calls = []

        def ask(system, content, max_tokens, temperature):
            calls.append(temperature)
            raise RuntimeError("cut off")
        self.assertEqual(fidelity._ask(ask, "s", [], 100), {"checks": [], "_unreadable": True})
        self.assertEqual(len(calls), 2)

    def test_ask_retry_recovers(self):
        answers = iter([RuntimeError("cut off"), {"checks": [1]}])

        def ask(*a):
            x = next(answers)
            if isinstance(x, Exception):
                raise x
            return x
        self.assertEqual(fidelity._ask(ask, "s", [], 100), {"checks": [1]})


class Verdict(unittest.TestCase):
    def test_verdicts(self):
        f = fidelity.finish
        self.assertEqual(f({"checks": [{"status": ""}]})["verdict"], "pass")
        self.assertEqual(f({"checks": [{"status": "ask"}]})["verdict"], "unsure")
        self.assertEqual(f({"checks": [], "owner": [{"status": "ask"}]})["verdict"], "unsure")
        for s in ("open", "agreed", "wrong", "escalated"):
            self.assertEqual(f({"checks": [{"status": s}]})["verdict"], "flawed", s)
        for s in ("dismissed", "ok", "fixed"):
            self.assertEqual(f({"checks": [{"status": s}]})["verdict"], "pass", s)

    def test_rules_count_like_checks(self):
        f = fidelity.finish({"checks": [{"status": ""}], "rules": [{"status": "open", "verdict": "no"}]})
        self.assertEqual(f["verdict"], "flawed")
        self.assertEqual(f["counts"]["findings"], 1)


class Log(Sandbox):
    def test_precision_from_the_owners_calls(self):
        fidelity.log("review", findings=4)
        fidelity.log("mark", status="agreed")
        fidelity.log("mark", status="agreed")
        fidelity.log("mark", status="dismissed")
        fidelity.log("approve", forced=True)
        s = fidelity.log_summary()
        self.assertEqual((s["reviews"], s["findings"], s["precision"], s["forced"]), (1, 4, 0.67, 1))


if __name__ == "__main__":
    unittest.main()
