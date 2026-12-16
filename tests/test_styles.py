"""Directing styles and genres: the cards, what the prompt writer gets, the monitor's style checks, and the measured
style rules on synthetic videos with a known look."""
import re
import subprocess
from unittest import mock

from helpers import FFMPEG, _VIDEO_CACHE, Sandbox, cr, director, fake_session, fidelity, make_video, secs_for, vr

import styles

L = secs_for(5.9)
# every director name and source film on the cards, plus the obvious spellings
NAMES = re.compile("|".join([re.escape(s["name"]) for s in styles.STYLES.values()]
                            + [re.escape(f) for f in styles.SOURCES.values() if len(f) > 4]
                            + [r"\bE\.T\.", "quentin", "sergio", "taxi driver", "pulp fiction"]), re.I)


def look_video(name, vf, src="testsrc2=s=640x352:r=24"):
    """A clip with a known look: vf is applied to a moving test picture (or src)."""
    _VIDEO_CACHE.mkdir(parents=True, exist_ok=True)
    out = _VIDEO_CACHE / f"look_{name}.mp4"
    if not out.is_file():
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"{src}:d={L}", "-vf", vf, "-pix_fmt", "yuv420p",
                        "-c:v", "libx264", "-preset", "ultrafast", str(out)], check=True, capture_output=True)
    return out


MIRROR = "crop=iw/2:ih:0:0,split[l][r];[r]hflip[f];[l][f]hstack"
# a symmetrical, pale, calm picture: the moving test pattern mirrored, washed towards pink, slowed right down
PASTEL_MIRROR = MIRROR + ",setpts=8*PTS,trim=duration=6,lutrgb=r=val*0.25+180:g=val*0.25+150:b=val*0.25+165"


class Cards(Sandbox):
    def test_every_style_is_complete(self):
        for k, s in styles.STYLES.items():
            for f in ("name", "hint", "look", "camera", "light", "pace", "sound", "music", "structure", "avoid", "checks", "measure", "join"):
                self.assertTrue(s.get(f), f"{k} has no {f}")
            self.assertGreaterEqual(len(s["checks"]), 2)
        for k, g in styles.GENRES.items():
            for f in ("name", "story", "setting", "sound", "check"):
                self.assertTrue(g.get(f), f"{k} has no {f}")

    def test_no_names_in_what_the_writer_gets(self):
        """Director names label the picker; the prompt writer gets the techniques only."""
        for k in styles.STYLES:
            for g in [None, *styles.GENRES]:
                text = styles.guide(styles.pick(k, g), scenes=True)
                self.assertIsNone(NAMES.search(text), f"{k}/{g}: {NAMES.search(text)}")

    def test_genres_name_real_example_styles(self):
        used = set()
        for k, g in styles.GENRES.items():
            self.assertTrue(g["examples"], f"{k} has no example styles")
            for s in g["examples"]:
                self.assertIn(s, styles.STYLES, f"{k} lists {s}")
                used.add(s)
        self.assertEqual(used, set(styles.STYLES))                   # every style is an example somewhere
        self.assertEqual(set(styles.SOURCES), set(styles.STYLES))    # and says what it is drawn from
        cat = styles.catalogue()
        leone = next(s for s in cat["styles"] if s["id"] == "leone")
        self.assertEqual((leone["source"], leone["genres"]), ("The Good, the Bad and the Ugly", ["western"]))

    def test_pick(self):
        self.assertIsNone(styles.pick())
        self.assertIsNone(styles.pick("nobody", "nothing"))
        self.assertEqual(styles.pick(None, "noir")["s"], None)
        self.assertEqual(styles.pick("lynch", strength="loud")["strength"], "full")
        self.assertEqual(styles.of({"style": "miller", "genre": "road", "strength": "light"})["genre"], "road")

    def test_strength_and_scenes_change_the_guide(self):
        full, light = styles.guide(styles.pick("anderson")), styles.guide(styles.pick("anderson", strength="light"))
        self.assertIn("Lean fully", full)
        self.assertIn("light touch", light)
        self.assertNotIn("How the film is built", full)
        self.assertIn("How the film is built", styles.guide(styles.pick("anderson"), scenes=True))
        self.assertEqual(styles.guide(None), "")


class Writer(Sandbox):
    def test_the_style_reaches_the_writer_and_the_planner(self):
        seen = []
        fake = lambda comfy, model, system, content, max_tokens: (seen.append(system) or {"clips": [{"title": "a", "seconds": 6}]}, 1)
        with mock.patch.object(director, "_lm_json", fake):
            director.write_prompt(None, "a chase", [], style=styles.pick("miller", "road"))
            director.plan_film(None, "a chase", [], style=styles.pick("lynch"))
            director.write_prompt(None, "a chase", [])
        self.assertIn("exact centre of the frame", seen[0])
        self.assertIn("Road movie", seen[0])
        self.assertIn("slow descent", seen[1])                       # the style's way of building a film
        self.assertNotIn("DIRECTING STYLE", seen[2])                 # no style: the instructions as before

    def test_a_malformed_answer_is_asked_again_once(self):
        import contextlib
        tries = []

        @contextlib.contextmanager
        def session(comfy, model=None, doing=""):
            def ask(system, content, max_tokens, temperature=0.4):
                tries.append((max_tokens, temperature))
                if len(tries) == 1:
                    raise RuntimeError("cut off")
                return {"shot": "x"}
            yield ask
        with mock.patch.object(director, "lm_session", session):
            data, _ = director._lm_json(None, "m", "sys", "idea", 2000)
        self.assertEqual((data, tries), ({"shot": "x"}, [(2000, 0.4), (3000, 0.2)]))

    def test_a_take_keeps_its_style_for_the_fix_round(self):
        rec = self.take(make_video("good", L))
        rec["director"].update(style="spielberg", genre="scifi")
        cr.save_run(rec)
        src = cr.source_of(rec["id"])
        self.assertEqual((src["style"]["style"], src["style"]["genre"]), ("spielberg", "scifi"))
        got = {}
        fake = lambda *a, **k: (got.update(system=a[2]) or {"summary": "x"}, 1)
        with mock.patch.object(director, "_lm_json", fake):
            director.fix_prompt(None, "h3", src["sections"], cr.abs_refs(src["refs"]), "", [], style=src["style"])
        self.assertIn("backlight", got["system"])


class MonitorChecks(Sandbox):
    def test_style_checks_go_with_the_longest_shot(self):
        sec = self.sections()
        shots, _, _ = fidelity.checklist(sec, self.refs(), L, style=styles.pick("anderson", "western"))
        longest = max(shots, key=lambda s: s["end"] - s["start"])
        ids = [c["id"] for c in longest["checks"] if c["kind"] == "style"]
        self.assertEqual(ids, [f"s{longest['shot']}.st1", f"s{longest['shot']}.st2", f"s{longest['shot']}.gn1"])
        self.assertEqual(sum(c["kind"] == "style" for s in shots for c in s["checks"]), 3)

    def test_a_missed_style_goes_to_the_owner(self):
        checks = [{"id": "s1.st1", "kind": "style", "want": "Style: symmetrical"},
                  {"id": "s1.action", "kind": "action", "want": "walks"}]
        data = {"checks": [{"id": "s1.st1", "verdict": "no", "seen": "The subject stands at the left edge."},
                           {"id": "s1.action", "verdict": "no", "seen": "Nobody walks; the yard is empty."}]}
        out = {c["id"]: c["status"] for c in fidelity._answers(data, checks, [])}
        self.assertEqual(out, {"s1.st1": "ask", "s1.action": "open"})
        unclear = fidelity._answers({"checks": [{"id": "s1.st1", "verdict": "unclear"}]}, checks[:1], [])
        self.assertEqual(unclear[0]["status"], "")                   # can't tell from frames: nothing to nag about

    def test_monitor_runs_style_checks_and_rules_on_a_styled_take(self):
        rec = self.take(make_video("good", L))
        rec["director"]["style"] = "anderson"
        cr.save_run(rec)
        s = fake_session("yes")
        with mock.patch.object(director, "lm_session", s):
            cr.run_monitor(self.comfy, {"id": rec["id"]})
        f = cr.read_run(rec["id"])["fidelity"]
        self.assertTrue(any(c["kind"] == "style" for c in f["checks"]))
        rules = {r["id"]: r for r in f["rules"]}
        self.assertIn("st.symmetry", rules)
        self.assertEqual(rules["st.symmetry"]["status"], "ask")      # a test pattern is not symmetrical: your call
        self.assertNotEqual(f["verdict"], "flawed")                  # style alone never blocks


class Measured(Sandbox):
    def test_look_stats_tell_symmetry_colour_and_calm(self):
        plain = vr.look_stats(make_video("good", L))
        mirror = vr.look_stats(look_video("mirror", MIRROR))
        pastel = vr.look_stats(look_video("pastel_mirror", PASTEL_MIRROR))
        self.assertLess(plain["symmetry"], 0.3)
        self.assertGreater(mirror["symmetry"], 0.9)
        self.assertGreater(pastel["bright"], plain["bright"])
        self.assertLess(pastel["sat"], plain["sat"])
        self.assertLess(pastel["motion"], plain["motion"])

    def test_warm_and_cool(self):
        orange = vr.look_stats(look_video("orange", "null", "color=c=0xd9792b:s=640x352:r=24"))
        teal = vr.look_stats(look_video("teal", "null", "color=c=0x2b8a8f:s=640x352:r=24"))
        self.assertEqual((orange["warm"], teal["warm"]), (1.0, 0.0))

    def test_style_rules_pass_on_the_look_they_describe(self):
        v = look_video("pastel_mirror", PASTEL_MIRROR)
        rules = {r["id"]: r for r in vr.style_rules(styles.pick("anderson"), v, L, cuts=[2.0])}
        for k in ("st.symmetry", "st.bright", "st.sat", "st.motion", "st.pace"):
            self.assertEqual(rules[k]["verdict"], "yes", f"{k}: {rules[k]['seen']}")
        off = {r["id"]: r for r in vr.style_rules(styles.pick("anderson"), make_video("good", L), L, cuts=[])}
        self.assertEqual((off["st.symmetry"]["verdict"], off["st.symmetry"]["status"]), ("no", "ask"))
        self.assertIn("Measured", off["st.symmetry"]["seen"])
        self.assertEqual(off["st.pace"]["verdict"], "no")            # no cut at all is too slow for this style

    def test_pace_for_a_fast_style(self):
        cuts = [0.8, 1.6, 2.4, 3.2]
        fast = {r["id"]: r for r in vr.style_rules(styles.pick("miller"), make_video("good", L), L, cuts=cuts)}
        self.assertEqual(fast["st.pace"]["verdict"], "yes")
        slow = {r["id"]: r for r in vr.style_rules(styles.pick("lynch"), make_video("good", L), L, cuts=cuts)}
        self.assertEqual(slow["st.pace"]["verdict"], "no")

    def test_no_style_no_style_rules(self):
        self.assertEqual(vr.style_rules(None, make_video("good", L), L, []), [])
        self.assertEqual(vr.style_rules(styles.pick(None, "noir"), make_video("good", L), L, []), [])
