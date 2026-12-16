"""A film's reference library can hold more than H3 takes in one clip: each clip uses its own references (picked by the
planner and the labels, or by hand), renumbered to what that clip's graph wires in."""
import json
from unittest import mock

from helpers import Sandbox, make_picture, cr, director


def lib(n_pics, n_sounds=0, labels=None):
    labels = labels or {}
    refs = [{"path": f"uploads/p{i + 1}.png", "kind": "image", "role": labels.get(i + 1, ("", ""))[0],
             "labels": labels.get(i + 1, ("", ""))[1]} for i in range(n_pics)]
    refs += [{"path": f"uploads/s{i + 1}.wav", "kind": "audio", "role": f"Voice {i + 1}"} for i in range(n_sounds)]
    return refs


SUBJ = ("<Subject 1> is Biscuit, a skater, whose appearance comes from <Picture 1>.\n"
        "<Subject 2> is Rex the dog, from <Picture 11>.\n"
        "<Subject 3> is the setting: a cantina, from <Picture 12>.")


class Picking(Sandbox):
    def test_old_films_that_fit_use_every_reference(self):
        refs = lib(3)
        sub = director.clip_refs(refs, {"sections": {}})
        self.assertEqual([r["tag"] for r in sub], ["<Picture 1>", "<Picture 2>", "<Picture 3>"])

    def test_the_library_may_exceed_one_clip(self):
        self.assertEqual(len(director.tag_refs(lib(14), limit=False)), 14)
        with self.assertRaises(ValueError):
            director.tag_refs(lib(14))

    def test_a_clip_is_renumbered_and_unused_tags_become_words(self):
        refs = lib(12, labels={11: ("Rex", "dog, front"), 12: ("The cantina", "")})
        clip = {"refs": ["uploads/p11.png", "uploads/p12.png"],
                "sections": {"keep": "<Subject 2>: fully_preserved - exactly as in <Picture 11>.",
                             "shot": "[Shot 1] At 00:00.000, <Subject 2> trots into <Subject 3> (<Picture 12>)."}}
        sub, secs = director.clip_view(refs, {"subjects": SUBJ, "music": ""}, clip)
        self.assertEqual([(r["tag"], r["film_tag"]) for r in sub], [("<Picture 1>", "<Picture 11>"), ("<Picture 2>", "<Picture 12>")])
        self.assertIn("exactly as in <Picture 1>.", secs["keep"])
        self.assertIn("(<Picture 2>)", secs["shot"])
        self.assertIn("Rex the dog, from <Picture 1>", secs["subjects"])
        self.assertNotIn("<Picture 11>", secs["subjects"])
        self.assertIn("Biscuit, a skater, whose appearance comes from another reference", secs["subjects"])

    def test_unclip_turns_a_fix_back_into_library_tags(self):
        refs = lib(12)
        clip = {"refs": ["uploads/p11.png", "uploads/p12.png"], "sections": {}}
        back = director.unclip({"shot": "<Picture 2> then <Picture 1>"}, refs, {"subjects": SUBJ}, clip)
        self.assertEqual(back["shot"], "<Picture 12> then <Picture 11>")

    def test_labels_bring_in_a_subjects_pictures(self):
        refs = lib(12, labels={1: ("Biscuit", "side, full body"), 2: ("Biscuit", "front, close-up"), 11: ("Rex", "dog")})
        lib_t = director.tag_refs(refs, limit=False)
        clip = {"sections": {"shot": "[Shot 1] At 00:00.000, <Subject 1> slides down the ramp past the camera."}}
        picked = director.pick_refs(lib_t, clip, {"subjects": SUBJ})
        self.assertIn("uploads/p1.png", picked)       # on Subject 1's line
        self.assertNotIn("uploads/p2.png", picked)    # another view of Biscuit, which the clip never asked for
        self.assertNotIn("uploads/p11.png", picked)   # Rex isn't in this clip

    def test_a_name_in_the_text_brings_its_picture_but_a_shared_word_does_not(self):
        refs = lib(4, labels={1: ("Han Solo's appearance", "Han Solo, side"), 2: ("Starship Model", ""),
                              3: ("Biscuit walking / Dog's general build", "Dog, side"), 4: ("Dog near a doorway", "Dog, front")})
        lib_t = director.tag_refs(refs, limit=False)
        clip = {"sections": {"keep": "The dog: fully_preserved - its appearance as in <Picture 4>.",
                             "shot": "[Shot 1] At 00:00.000, the dog looks at a model of a house."}}
        self.assertEqual(director.pick_refs(lib_t, clip), ["uploads/p4.png"])      # not Han, the starship or a 2nd dog
        clip["sections"]["shot"] += " Han Solo walks in."
        self.assertEqual(director.pick_refs(lib_t, clip), ["uploads/p1.png", "uploads/p4.png"])

    def test_over_the_limit_one_per_subject_then_the_view_the_shot_wants(self):
        people = ["Ann", "Bo", "Cy", "Di", "Ed", "Flo", "Gus", "Hal", "Ivy", "Jo"]
        labels = {i: (people[i - 1], "front") for i in range(1, 11)}
        labels[11] = ("Ann", "side, full body")
        refs = lib(11, labels=labels)
        lib_t = director.tag_refs(refs, limit=False)
        clip = {"sections": {"shot": "[Shot 1] " + ", ".join(f"<Picture {i}>" for i in range(1, 12)) + " walks past the camera."}}
        picked = director.pick_refs(lib_t, clip)
        self.assertEqual(len(picked), 9)
        names = {r["path"]: r["role"] for r in refs}
        self.assertEqual(len({names[p] for p in picked}), 9)          # nine different people, none doubled
        self.assertIn("uploads/p11.png", picked)                       # Ann's side view suits "walks past"
        self.assertNotIn("uploads/p1.png", picked)

    def test_sounds_are_capped_too(self):
        refs = lib(1, n_sounds=5)
        lib_t = director.tag_refs(refs, limit=False)
        clip = {"sections": {"sound": " ".join(f"<Audio {i}>" for i in range(1, 6))}}
        self.assertEqual(sum(p.endswith(".wav") for p in director.pick_refs(lib_t, clip)), 3)

    def test_paths_match_however_they_are_written(self):
        refs = lib(2)
        absolute = str(director.ROOT / "uploads" / "p2.png")
        sub = director.clip_refs(refs, {"refs": [absolute], "sections": {}})
        self.assertEqual([r["path"] for r in sub], ["uploads/p2.png"])


class PlanAndRender(Sandbox):
    def setUp(self):
        super().setUp()
        self.comfy.upload = lambda p: "up_" + str(p).replace("\\", "/").split("/")[-1]

    def pics(self, n):
        out = []
        for i in range(n):
            p = self.tmp / "uploads" / f"p{i + 1}.png"
            make_picture(p)
            out.append({"path": str(p), "kind": "image", "role": f"Person {i + 1}", "labels": ""})
        return out

    def test_planner_choice_and_labels_come_back(self):
        refs = self.pics(12)
        answer = {"roles": {}, "labels": {"<Picture 12>": "Rex, front"}, "subjects": "<Subject 1> is Rex, from <Picture 12>.",
                  "music": "None.", "clips": [{"title": "Rex", "seconds": 6, "refs": ["<Picture 12>", "Picture 3", "<Picture 5>"],
                                               "summary": "[reference generation] Rex.", "keep": "",
                                               "shot": "[Shot 1] <Subject 1> sits by <Picture 3>.", "sound": ""}]}
        with mock.patch.object(director, "_lm_json", lambda *a, **k: (answer, 1)):
            res = director.plan_film(self.comfy, "idea", refs)
        self.assertEqual(res["labels"]["<Picture 12>"], "Rex, front")
        # Picture 5 was chosen but nothing in the clip is about it: it would only leak into the picture
        self.assertEqual(res["clips"][0]["refs"], [refs[2]["path"], refs[11]["path"]])

    def plan(self, refs, answer):
        with mock.patch.object(director, "_lm_json", lambda *a, **k: (answer, 1)):
            return director.plan_film(self.comfy, "idea", refs)

    def named(self, n, names):
        refs = self.pics(n)
        for i, (role, labels) in names.items():
            refs[i - 1].update(role=role, labels=labels)
        return refs

    def test_a_plan_with_plain_names_gets_numbered_subjects(self):
        refs = self.named(3, {1: ("Biscuit walking", "Dog, side"), 2: ("Dog near a doorway", "Dog, front"),
                              3: ("The Bar", "The Bar, interior")})
        answer = {"subjects": "Dog: A small terrier with a tan face. Pirate: A scarred man in a long coat.", "music": "None.",
                  "clips": [{"title": "Drinks", "seconds": 8, "refs": ["<Picture 2>", "<Picture 3>"],
                             "summary": "[reference generation] The dog waits.",
                             "keep": "<Dog> (appears in [Shot 1]): fully_preserved - keep the dog exactly as in <Picture 2>.",
                             "shot": "The target video is photorealistic.\n[Shot 1] At 00:00.000, <Dog> sits while the Pirate stares."
                                     " <Twi'lek Server> brings a tray.",
                             "sound": "The dog's tail thumps."}]}
        res = self.plan(refs, answer)
        subjects = res["shared"]["subjects"].splitlines()
        self.assertEqual(subjects[0], "<Subject 1> is Dog, A small terrier with a tan face, whose appearance comes from <Picture 2>.")
        self.assertEqual(subjects[1], "<Subject 2> is Pirate, A scarred man in a long coat.")
        secs = res["clips"][0]["sections"]
        self.assertEqual(subjects[2], "<Subject 3> is Twi'lek Server.")           # only ever written as a made-up tag
        self.assertIn("<Subject 1> sits while <Subject 2> stares. <Subject 3> brings a tray.", secs["shot"])
        self.assertIn("<Subject 1>'s tail thumps", secs["sound"])
        self.assertTrue(secs["keep"].startswith("<Subject 1> (appears in [Shot 1]): fully_preserved"))

    def test_every_clip_names_its_place_and_takes_only_the_look_of_a_character(self):
        refs = self.named(4, {1: ("Biscuit", "Dog, side"), 2: ("Cantina Outside", "Cantina, exterior"),
                              3: ("The Bar", "The Bar, interior"), 4: ("Starship Model", "")})
        clip = lambda shot, chosen: {"title": "c", "seconds": 8, "refs": chosen, "summary": "[reference generation] x.",
                                     "keep": "<Subject 1> (appears in [Shot 1]): fully_preserved - exactly as in <Picture 1>.",
                                     "shot": "The target video is photorealistic.\n[Shot 1] At 00:00.000, " + shot, "sound": ""}
        answer = {"subjects": "<Subject 1> is a small dog, whose appearance comes from <Picture 1>.", "music": "None.",
                  "clips": [clip("<Subject 1> trots into the bar.", ["<Picture 1>", "<Picture 3>"]),
                            clip("<Subject 1> eats, inside the cantina bar.", ["<Picture 1>"]),
                            clip("<Subject 1> naps under a model starfighter.", ["<Picture 1>"])]}
        res = self.plan(refs, answer)
        one, two, three = res["clips"]
        for c in (one, two):                                   # chosen, then by its words (and the clip before it)
            self.assertEqual(c["refs"], [refs[0]["path"], refs[2]["path"]])
            self.assertIn("It takes place in <Subject 2>.", c["sections"]["shot"].splitlines()[0])
            self.assertIn("<Subject 2> (the setting, in every shot): partially_preserved - keep the place as in <Picture 3>.",
                          c["sections"]["keep"])
        self.assertEqual(three["refs"], [refs[0]["path"]])     # "model" alone brings no starship; no place is invented
        self.assertNotIn("takes place", three["sections"]["shot"])
        self.assertEqual(res["shared"]["subjects"].count("is the setting: The Bar"), 1)
        for c in res["clips"]:
            dog, *rest = c["sections"]["keep"].splitlines()
            self.assertTrue(dog.endswith("Take only the look from <Picture 1>, not that photo's background, floor or furniture."))
            self.assertFalse(any("background" in line for line in rest))      # a place keeps its background

    def test_one_clip_prompts_take_only_the_look_too(self):
        refs = self.named(1, {1: ("Biscuit", "Dog, side")})
        answer = {"subjects": "<Subject 1> is a dog, from <Picture 1>.", "summary": "s", "sound": "", "music": "None.",
                  "keep": "<Subject 1> (appears throughout [Shot 1]): fully_preserved - keep it exactly as in <Picture 1>.",
                  "shot": "The target video is photorealistic.\n[Shot 1] <Subject 1> sits."}
        with mock.patch.object(director, "_lm_json", lambda *a, **k: (answer, 1)):
            res = director.write_prompt(self.comfy, "idea", refs)
        self.assertIn("not that photo's background", res["sections"]["keep"])

    def test_each_clip_graph_gets_only_its_references(self):
        refs = self.pics(12)
        clips = [{"title": "one", "seconds": 5.9, "refs": [r["path"] for r in refs[:9]],
                  "sections": {"summary": "[reference generation] a", "keep": "", "sound": "",
                               "shot": "[Shot 1] At 00:00.000, <Picture 1> and <Picture 9>."}},
                 {"title": "two", "seconds": 5.9, "refs": [refs[10]["path"], refs[11]["path"]],
                  "sections": {"summary": "[reference generation] b", "keep": "", "sound": "",
                               "shot": "[Shot 1] At 00:00.000, <Picture 11> meets <Picture 12>."}}]
        film = cr.start_film(self.comfy, {"name": "f", "refs": refs, "clips": clips, "shared": {"subjects": "", "music": ""},
                                          "size": "preview", "seed": 5}, {})
        for part, want in zip(film["parts"], (9, 2)):
            g = json.loads((cr.RUNS / part / "graph_api.json").read_text(encoding="utf8"))
            imgs = [k for k in g[director.N_R2V]["inputs"] if k.startswith("ref_images.")]
            self.assertEqual(len(imgs), want)
        prompt2 = (cr.RUNS / film["parts"][1] / "prompt.txt").read_text(encoding="utf8")
        self.assertIn("<Picture 1> meets <Picture 2>", prompt2)
        src = cr.source_of(film["id"], 2)                      # fixes and checks see the clip as it was rendered
        self.assertEqual(len(src["refs"]), 2)
        self.assertIn("<Picture 1> meets <Picture 2>", src["sections"]["shot"])

    def test_a_fix_of_one_clip_is_stored_with_library_tags(self):
        refs = self.pics(12)
        clips = [{"title": "two", "seconds": 5.9, "refs": [refs[10]["path"], refs[11]["path"]],
                  "sections": {"summary": "[reference generation] b", "keep": "", "sound": "",
                               "shot": "[Shot 1] At 00:00.000, <Picture 11> meets <Picture 12>."}}]
        film = cr.start_film(self.comfy, {"name": "f", "refs": refs, "clips": clips, "shared": {"subjects": "", "music": ""},
                                          "size": "preview", "seed": 5}, {})
        v2 = cr.redo_film_clips(self.comfy, film["id"], {1: {"shot": "[Shot 1] At 00:00.000, <Picture 2> waves at <Picture 1>."}}, {}, "Ann")
        self.assertEqual(v2["director"]["clips"][0]["sections"]["shot"], "[Shot 1] At 00:00.000, <Picture 12> waves at <Picture 11>.")
        prompt = (cr.RUNS / v2["parts"][0] / "prompt.txt").read_text(encoding="utf8")
        self.assertIn("<Picture 2> waves at <Picture 1>", prompt)
