"""Stills (Qwen-Image 2.1): the prompt the Director sends and the graph it builds."""
import unittest
from unittest import mock

import helpers  # noqa: F401  (sandboxes the asset library)
import director

PICS = [{"path": "a.jpg", "kind": "image", "role": "the Wookiee"}, {"path": "b.jpg", "kind": "image", "role": "Biscuit"},
        {"path": "s.mp3", "kind": "audio", "role": "theme song"}, {"path": "c.jpg", "kind": "image", "role": "the bar"}]


class FakeComfy:
    def upload(self, p):
        return p.name


class StillPrompt(unittest.TestCase):
    def test_picture_tags_become_image_tags_in_wiring_order(self):
        out = director.still_prompt("<Picture 2> sits in <Picture 3>, humming <Audio 1>.", PICS)
        self.assertTrue(out.startswith("<image2> sits in <image3>, humming the theme song."))
        self.assertIn("<image1> is Wookiee (the Wookiee)", out)            # the picture the text doesn't name is still explained
        self.assertIn("<image2> is Biscuit: take only Biscuit's look from it", out)   # named too: look only, once

    def test_pictures_of_one_character_are_grouped(self):
        refs = [{"path": "w.jpg", "kind": "image", "role": "Wookie's body"},
                {"path": "j1.jpg", "kind": "image", "role": "Biscuit's sitting appearance"},
                {"path": "j2.jpg", "kind": "image", "role": "Biscuit in profile", "labels": ""},
                {"path": "j3.jpg", "kind": "image", "role": "dog walking", "labels": "Biscuit, full body"}]
        out = director.still_prompt("They walk.", refs)
        self.assertIn("<image2>, <image3> and <image4> all show Biscuit, a dog, from different views: take only Biscuit's look from them, not their pose, place or background; draw Biscuit once, as a dog", out)
        self.assertIn("<image1> is Wookie (Wookie's body): take only Wookie's look", out)
        self.assertEqual(director.still_prompt(out, refs), out)        # sent again: not explained twice

    def test_one_picture_per_character_for_clip_stills(self):
        refs = [{"path": "w.jpg", "kind": "image", "role": "Wookie's body"},
                {"path": "j1.jpg", "kind": "image", "role": "Biscuit sitting"},
                {"path": "j2.jpg", "kind": "image", "role": "Biscuit in profile"}]
        self.assertEqual([r["path"] for r in director.still_pictures(refs, one_each=True)], ["w.jpg", "j1.jpg"])
        out = director.still_prompt("<Picture 3> runs.", refs, one_each=True)
        self.assertTrue(out.startswith("<image2> runs."))            # the left-out picture points at the one kept
        self.assertIn("<image2> is Biscuit (Biscuit sitting): take only Biscuit's look from it, not its pose, place or background; draw Biscuit once", out)
        named = director.still_prompt("The Wookie and Biscuit walk. Biscuit barks.", refs, one_each=True)
        self.assertTrue(named.startswith("The Wookie (<image1>) and Biscuit (<image2>) walk. Biscuit barks."))
        g = director.build_still_graph(FakeComfy(), refs, out, one_each=True)
        self.assertEqual(sum(k.startswith("images.") for k in g["5"]["inputs"]), 2)

    def test_subjects_get_their_names_and_pictures(self):
        subjects = "<Subject 1> is Biscuit, a small dog, whose look comes from <Picture 2>."
        out = director.still_prompt("<Subject 1> barks.", PICS, subjects)
        self.assertTrue(out.startswith("Biscuit (<image2>) barks."))

    def test_planner_names_in_brackets_are_used(self):
        out = director.still_prompt("Then <Subject 2> (Wookiee) steps down.", PICS)
        self.assertTrue(out.startswith("Then Wookiee (<image1>) steps down."))

    def test_first_frame_takes_only_the_opening_moment(self):
        secs = {"summary": "[reference generation] They land.",
                "shot": "The target video is photorealistic.\n[Shot 1] At 00:00.000, The ramp drops. At 00:02.000, They walk out.\n"
                        "[Shot 2] At 00:05.000, Close-up."}
        out = director.still_from_clip(secs, PICS)
        self.assertIn("The image is photorealistic.", out)
        self.assertIn("one frozen instant. The ramp drops.", out)
        self.assertNotIn("They land", out)          # the summary tells the whole clip
        self.assertNotIn("walk out", out)
        self.assertNotIn("Close-up", out)
        self.assertNotIn("00:00", out)

    def test_a_clips_first_frame_is_one_moment(self):
        secs = {"shot": "[Shot 1] At 00:00.000, A massive shot shows the Wookiee and Biscuit on the ramp of the ship. "
                        "Wookiee steps down first, followed closely by Biscuit. The camera follows them from behind."}
        out = director.still_from_clip(secs, PICS)
        self.assertIn("on the ramp of the ship.", out)
        self.assertNotIn("followed", out)
        self.assertNotIn("camera follows", out)
        self.assertEqual(director.one_moment("He sits down, then he throws the man."), "He sits down.")

    def test_a_characters_note_loses_the_photos_pose_and_background(self):
        looks = ("An indoor setting with visible hardwood flooring. A small terrier mix type dog, featuring black, grey, "
                 "and white fur, is captured mid-stride, walking towards the viewer.")
        self.assertEqual(director.appearance_only(looks), "A small terrier mix type dog, featuring black, grey, and white fur")
        refs = [{"path": "w.jpg", "kind": "image", "role": "Wookie's face", "labels": "Wookie, front"},
                {"path": "d.jpg", "kind": "image", "role": "Biscuit walking / Dog's build", "labels": "Dog, side", "looks": looks},
                {"path": "b.jpg", "kind": "image", "role": "The Bar", "looks": "The interior of a dim bar, patrons in the background."}]
        out = director.still_prompt("The Wookiee from <Picture 1> stands by Biscuit, a dog from <Picture 2>, "
                                    "in the bar from <Picture 3>.", refs)
        self.assertEqual(out.count("<image2>"), 2)          # once in the prompt, once in the reference line
        self.assertIn("<image2> is Biscuit, a dog (A small terrier mix type dog, featuring black, grey, and white fur): take only "
                      "Biscuit's look from it, not its pose, place or background; draw Biscuit once, as a dog", out)
        self.assertNotIn("mid-stride", out)
        self.assertIn("<image3> is the place (The interior of a dim bar, patrons in the background)", out)

    def test_each_writer_is_told_what_it_makes(self):
        text = lambda c: c[0]["text"]
        story = "They land. Then they walk into the bar. Suddenly a fight starts. He sits down."
        still = text(director._ref_content(story, [], "still"))
        self.assertTrue(still.startswith("You are writing for: ONE STILL PICTURE"))
        self.assertIn("written as a story for a video", still)
        self.assertNotIn("written as a story", text(director._ref_content("Biscuit on a stool, smiling.", [], "still")))
        self.assertTrue(text(director._ref_content(story, [], "clip")).startswith("You are writing for: ONE VIDEO CLIP"))
        self.assertTrue(text(director._ref_content(story, [], "film")).startswith("You are writing for: A FILM"))
        self.assertTrue(text(director._ref_content(story, [])).startswith("Idea:"))


class WriteStill(unittest.TestCase):
    def test_writer_gets_only_pictures_and_answers_in_page_tags(self):
        seen = {}

        def fake_lm(comfy, model, system, content, max_tokens):
            seen["text"] = content[0]["text"]
            return {"prompt": "Biscuit, the small dog from <image2>, sits in the bar from <Picture 4>.",
                    "roles": {"<Picture 2>": "Biscuit"}, "labels": {}, "notes": "one dog"}, 12
        with mock.patch.object(director, "_lm_json", fake_lm), mock.patch.object(director, "_image_part", lambda p: None):
            r = director.write_still(None, "Biscuit in the bar", PICS)
        self.assertNotIn("audio", seen["text"])                     # sounds are not shown to the writer
        self.assertEqual(r["prompt"], "Biscuit, the small dog from <Picture 2>, sits in the bar from <Picture 4>.")
        self.assertEqual(r["uses"], ["<Picture 2>", "<Picture 4>"])
        self.assertEqual(r["roles"]["<Picture 1>"], "the Wookiee")   # the user's own role wins

    def test_every_writer_studies_the_pictures_and_keeps_what_it_saw(self):
        refs = [{"path": "a.jpg", "kind": "image", "role": "Biscuit", "looks": "tan face, black back"},
                {"path": "b.jpg", "kind": "image", "role": "the bar"}]
        calls = []

        def fake_lm(comfy, model, system, content, max_tokens):
            calls.append((system, content[0]["text"]))
            return {"looks": {"<Picture 1>": "a grey dog", "Picture 2": "dim neon bar, worn wood"},
                    "prompt": "x <Picture 1>", "summary": "s", "clips": [{"title": "t", "summary": "s", "shot": "x"}]}, 5
        with mock.patch.object(director, "_lm_json", fake_lm), mock.patch.object(director, "_image_part", lambda p: None):
            outs = [director.write_still(None, "i", refs), director.write_prompt(None, "i", refs),
                    director.plan_film(None, "i", refs)]
        for system, text in calls:
            self.assertIn("study every reference picture", system)
            self.assertIn("details already noted: tan face, black back", text)   # earlier notes go back in
        for out in outs:
            self.assertEqual(out["looks"], {"<Picture 1>": "tan face, black back",      # kept, not overwritten
                                            "<Picture 2>": "dim neon bar, worn wood"})   # new: filled in

    def test_clip_stills_carry_what_was_seen(self):
        refs = [{"path": "j1.jpg", "kind": "image", "role": "Biscuit sitting", "looks": "small terrier, tan face"},
                {"path": "j2.jpg", "kind": "image", "role": "Biscuit walking"}]
        out = director.still_prompt("Biscuit waits.", refs, one_each=True)
        self.assertIn("<image1> is Biscuit (small terrier, tan face): take only Biscuit's look from it, not its pose, place or background; draw Biscuit once", out)

    def test_a_pet_in_clothes_stays_the_pet(self):
        # "biscuit in a costume similar to Han Solo" drew a man in the costume and the dog beside him, and the photo
        # with two dogs drew two dogs
        refs = [{"path": "w.jpg", "kind": "image", "role": "Wookie's face", "labels": "Wookie, front"},
                {"path": "j3.jpg", "kind": "image", "role": "Biscuit's sitting appearance / Dog on the floor",
                 "labels": "Dog, side", "looks": "An indoor scene. Two dogs are visible: one small terrier mix with grey, "
                 "black, and white markings is positioned on the left. A second, larger dog is lying down next to it."},
                {"path": "j1.jpg", "kind": "image", "role": "Biscuit walking / Dog's general build", "labels": "Dog, side",
                 "looks": "A small terrier mix type dog, featuring black, grey, and white fur, is captured mid-stride."}]
        self.assertEqual([r["tag"] for r in director.still_pictures(refs)], ["<Picture 1>", "<Picture 3>"])
        out = director.still_prompt("biscuit in a costume with a white shirt beside the wookie (<Picture 1>).", refs)
        self.assertTrue(out.startswith("biscuit, a dog (<image2>), in a costume"), out)   # found in lower case, said what
        self.assertIn("<image2> is Biscuit, a dog (A small terrier mix type dog, featuring black, grey, and white fur)", out)
        self.assertIn("draw Biscuit once, as a dog; the dog itself wears the clothes", out)
        self.assertNotIn("second", out)
        self.assertEqual(director.appearance_only(refs[1]["looks"]), "small terrier mix with grey, black, and white markings")

    def test_any_named_character_says_what_it_is(self):
        squirrel = [{"path": "s.jpg", "kind": "image", "role": "Nutty", "labels": "Squirrel, front"}]
        out = director.still_prompt("nutty wears a tiny cape.", squirrel)
        self.assertTrue(out.startswith("nutty, a squirrel (<image1>), wears"), out)
        self.assertIn("<image1> is Nutty, a squirrel", out)
        self.assertIn("as a squirrel; the squirrel itself wears the clothes", out)
        owl = [{"path": "o.jpg", "kind": "image", "role": "Hoot", "labels": "Owl, side"}]
        self.assertIn("Hoot, an owl (<image1>)", director.still_prompt("Hoot sits.", owl))
        woman = [{"path": "m.jpg", "kind": "image", "role": "Maria", "labels": "Woman, front"}]
        out = director.still_prompt("Maria wears a red coat.", woman)
        self.assertTrue(out.startswith("Maria, a woman (<image1>), wears"), out)
        self.assertNotIn("itself wears", out)                       # a person in clothes is just a person
        person = [{"path": "j.jpg", "kind": "image", "role": "Biscuit smiling", "labels": "Biscuit, front"}]
        out = director.still_prompt("Biscuit wears a vest.", person)
        self.assertTrue(out.startswith("Biscuit (<image1>) wears"), out)  # nothing to add: the name is all there is
        self.assertIn("<image1> is Biscuit (Biscuit smiling)", out)
        # already said in the prompt: not twice
        dog = [{"path": "d.jpg", "kind": "image", "role": "Rex", "labels": "Dog"}]
        out = director.still_prompt("Rex, a brown dog, sits.", dog)
        self.assertTrue(out.startswith("Rex, a brown dog (<image1>), sits."), out)

    def test_suggest_labels_keeps_what_the_user_typed(self):
        refs = [{"path": "a.jpg", "kind": "image", "role": "Biscuit sitting", "labels": "Biscuit, front"},
                {"path": "b.jpg", "kind": "image", "role": "Biscuit walking"},
                {"path": "v.mp3", "kind": "audio"}]
        seen = {}

        def fake_lm(comfy, model, system, content, max_tokens):
            seen["system"] = system
            return {"labels": {"<Picture 1>": "Dog, front", "<Picture 2>": "Biscuit, side, walking", "<Audio 1>": "Wookie, voice"},
                    "roles": {"<Audio 1>": "Wookie voice"}, "looks": {"<Picture 2>": "tan face"}}, 4
        with mock.patch.object(director, "_lm_json", fake_lm), mock.patch.object(director, "_image_part", lambda p: None):
            r = director.label_refs(None, refs)
        self.assertIn("SAME name", seen["system"])
        self.assertEqual(r["labels"], {"<Picture 1>": "Biscuit, front", "<Picture 2>": "Biscuit, side, walking",
                                       "<Audio 1>": "Wookie, voice"})
        self.assertEqual(r["roles"]["<Audio 1>"], "Wookie voice")
        self.assertEqual(r["looks"]["<Picture 2>"], "tan face")

    def test_suggested_labels_start_with_the_name_in_the_users_role(self):
        refs = [{"path": "a.jpg", "kind": "image", "role": "Biscuit sitting"},
                {"path": "b.jpg", "kind": "image", "role": "Biscuit walking"},
                {"path": "c.jpg", "kind": "image", "role": "Co-pilot's face"},
                {"path": "d.jpg", "kind": "image", "role": "The masked scoundrel"}]

        def fake_lm(comfy, model, system, content, max_tokens):     # what gemma did: a person called Biscuit, "the dog"
            return {"labels": {"<Picture 1>": "Biscuit, sitting, front view; The dog, sitting",
                               "<Picture 2>": "The dog, full body, walking", "<Picture 3>": "Co-pilot, close-up",
                               "<Picture 4>": "The masked scoundrel, full body"}}, 4
        with mock.patch.object(director, "_lm_json", fake_lm), mock.patch.object(director, "_image_part", lambda p: None):
            r = director.label_refs(None, refs)
        self.assertEqual(r["labels"]["<Picture 2>"], "Biscuit, full body, walking")
        self.assertEqual(r["labels"]["<Picture 1>"], "Biscuit, sitting, front view")
        self.assertEqual(r["labels"]["<Picture 3>"], "Co-pilot, close-up")
        self.assertEqual(r["labels"]["<Picture 4>"], "The masked scoundrel, full body")

    def test_a_story_is_not_a_still(self):
        story = ("Biscuit and the Wookiee exit the ship. After barking briefly as they move, the camera follows them into "
                 "the bar. Suddenly, an interloper approaches, sneering, \"Sure looks tasty.\" The Wookiee stands up.")
        found = director.still_story(story)
        self.assertIn("sequence words", found)
        self.assertIn("dialogue", found)
        self.assertEqual(director.still_story("One Wookiee sits on a bar stool next to Biscuit (<Picture 2>), both "
                                              "looking at the camera, warm light."), [])

    def test_write_still_retries_a_story_as_one_moment(self):
        calls = []

        def fake_lm(comfy, model, system, content, max_tokens):
            calls.append(content)
            if len(calls) == 1:
                return {"moment": "Biscuit on the table", "prompt": "They exit the ship, then walk into the bar."}, 5
            return {"prompt": "Biscuit (<image1>) sits on the bar table, looking at the camera."}, 4
        refs = [{"path": "a.jpg", "kind": "image", "role": "Biscuit"}]
        with mock.patch.object(director, "_lm_json", fake_lm), mock.patch.object(director, "_image_part", lambda p: None):
            r = director.write_still(None, "a long story", refs)
        self.assertEqual(len(calls), 2)
        self.assertEqual(r["prompt"], "Biscuit (<Picture 1>) sits on the bar table, looking at the camera.")
        self.assertEqual(r["story"], [])
        self.assertEqual(r["moment"], "Biscuit on the table")
        self.assertEqual(r["seconds"], 9)

    def test_no_pictures_no_writing(self):
        with self.assertRaises(ValueError):
            director.write_still(None, "x", [{"path": "s.mp3", "kind": "audio"}])

    def test_only_the_named_pictures_are_sent(self):
        text = "Biscuit from <Picture 2> in the bar from <Picture 3>."
        only = director.named_pictures(text)
        self.assertEqual([r["path"] for r in director.still_pictures(PICS, only=only)], ["b.jpg", "c.jpg"])
        out = director.still_prompt(text, PICS, only=only)
        self.assertTrue(out.startswith("Biscuit (<image1>) from <image1> in the bar from <image2>.")
                        or out.startswith("Biscuit from <image1> in the bar from <image2>."))
        self.assertNotIn("<image3>", out)


class StillGraph(unittest.TestCase):
    def test_fast_uses_turbo_lora_and_pictures_only(self):
        g = director.build_still_graph(FakeComfy(), PICS, "p", "video", fast=True, seed=7)
        self.assertEqual(g["8"]["inputs"]["steps"], 8)
        self.assertEqual(g["7"]["inputs"]["model"], ["4", 0])
        self.assertEqual((g["6"]["inputs"]["width"], g["6"]["inputs"]["height"]), (1280, 704))
        self.assertEqual(sorted(k for k in g["5"]["inputs"] if k.startswith("images.")), ["images.image_1", "images.image_2", "images.image_3"])
        self.assertEqual(g["203"]["inputs"]["image"], "c.jpg")

    def test_full_quality_has_no_lora(self):
        g = director.build_still_graph(FakeComfy(), PICS[:1], "p", fast=False, seed=7)
        self.assertNotIn("4", g)
        self.assertEqual(g["8"]["inputs"]["steps"], 25)
        self.assertEqual(g["8"]["inputs"]["seed"], 7)

    def test_at_most_16_pictures(self):
        many = [{"path": f"{i}.jpg", "kind": "image"} for i in range(20)]
        g = director.build_still_graph(FakeComfy(), many, "p")
        self.assertEqual(sum(k.startswith("images.") for k in g["5"]["inputs"]), 16)


if __name__ == "__main__":
    unittest.main()
