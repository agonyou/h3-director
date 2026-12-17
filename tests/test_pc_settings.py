"""This PC's own choices and checks: which language model does which kind of work, one soundtrack for a whole film,
and the daily look at whether anything has a newer version."""
import json
import pathlib
import subprocess
from unittest import mock

from helpers import FFMPEG, Sandbox, make_picture, cr, director

import updates

QWEN = "qwen/qwen4-35b-a3b"


class Writers(Sandbox):
    def test_every_kind_of_work_uses_gemma_until_set(self):
        self.assertEqual({director.writer(op) for op in director.WRITER_OPS}, {director.LM_MODEL})

    def test_one_kind_of_work_can_have_its_own_model(self):
        director.set_writers({"plan": QWEN})
        self.assertEqual(director.writer("plan"), QWEN)
        self.assertEqual(director.writer("write"), director.LM_MODEL)
        used = []
        answer = {"subjects": "", "music": "", "clips": [{"title": "a", "seconds": 6, "summary": "s", "keep": "", "shot": "x", "sound": ""}]}
        with mock.patch.object(director, "_lm_json", lambda comfy, model, *a: (used.append(model) or answer, 1)):
            director.plan_film(self.comfy, "idea", [])
            director.write_prompt(self.comfy, "idea", [])
            director.plan_film(self.comfy, "idea", [], model=director.LM_MODEL)       # a model asked for by name wins
        self.assertEqual(used, [QWEN, director.LM_MODEL, director.LM_MODEL])

    def test_unknown_models_and_jobs_are_refused_and_a_removed_model_falls_back(self):
        for bad in ({"plan": "someone/else"}, {"nonsense": QWEN}):
            with self.assertRaises(ValueError):
                director.set_writers(bad)
        director.SETTINGS.write_text(json.dumps({"writers": {"check": "gone/model"}}), encoding="utf8")
        self.assertEqual(director.writer("check"), director.LM_MODEL)

    def test_the_page_is_offered_only_installed_models(self):
        self.assertEqual([m["id"] for m in director.writers_view(installed=[])["models"]], [director.LM_MODEL])
        both = director.writers_view(installed=[{"id": QWEN, "type": "vlm"}])
        self.assertEqual([m["id"] for m in both["models"]], [director.LM_MODEL, QWEN])
        self.assertEqual(set(both["set"]), set(director.WRITER_OPS))

    def test_any_installed_model_that_reads_pictures_can_be_a_writer(self):
        mine = "someone/my-own-vision-model"
        have = [{"id": mine, "type": "vlm", "quantization": "Q4_K_M"}, {"id": "text/only", "type": "llm"},
                {"id": "an/embedder", "type": "embeddings"}]
        seen = {m["id"]: m for m in director.writers_view(installed=have)["models"]}
        self.assertEqual(list(seen), [director.LM_MODEL, mine])          # no text-only model: writers study pictures
        self.assertEqual(seen[mine]["name"], "my-own-vision-model")
        self.assertIn("Q4_K_M", seen[mine]["note"])
        with mock.patch.dict(director._installed, {"at": 9e12, "models": have}):
            director.set_writers({"write": mine})
            self.assertEqual(director.writer("write"), mine)
            with self.assertRaises(ValueError):
                director.set_writers({"write": "text/only"})
        with mock.patch.dict(director._installed, {"at": 9e12, "models": []}):   # removed from LM Studio since
            self.assertEqual(director.writer("write"), director.LM_MODEL)

    def test_lm_studio_not_answering_keeps_the_last_list(self):
        have = [{"id": "someone/my-own-vision-model", "type": "vlm"}]
        with mock.patch.dict(director._installed, {"at": 0.0, "models": have}), \
                mock.patch.object(director, "lm_models", lambda: None):
            self.assertEqual(director.lm_installed(), have)


class Soundtrack(Sandbox):
    def setUp(self):
        super().setUp()
        self.comfy.upload = lambda p: "up_" + str(p).replace("\\", "/").split("/")[-1]

    def track(self, seconds=20):
        p = self.tmp / "uploads" / "song.wav"
        p.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-t", str(seconds), "-i", "sine=frequency=330",
                        str(p)], check=True, capture_output=True)
        return p

    def seconds_of(self, f):
        p = subprocess.run([FFMPEG, "-i", str(f), "-f", "null", "-"], capture_output=True, text=True)
        h, m, s = [x for x in p.stderr.split("time=")[-1].split()[0].split(":")]
        return int(h) * 3600 + int(m) * 60 + float(s)

    def test_each_clip_starts_where_the_one_before_handed_over(self):
        self.assertEqual(director.film_frames([{"seconds": 8}, {"seconds": 10}, {"seconds": 6}], True), [192, 243, 141])
        frames = [192, 243, 141]
        self.assertEqual(director.soundtrack_start(frames, 0, True), 0)
        self.assertEqual(director.soundtrack_start(frames, 2, True), (192 - 39 + 243 - 39) / 24)   # the overlap plays once
        self.assertEqual(director.soundtrack_start(frames, 2, False), (192 + 243) / 24)

    def test_a_piece_is_exactly_the_clips_length_even_past_the_end(self):
        src = self.track(10)
        a = cr.cut_soundtrack(src, 2, 8.0, self.tmp / "a.flac")
        b = cr.cut_soundtrack(src, 9, 5.875, self.tmp / "b.flac")        # one second of song, then silence
        c = cr.cut_soundtrack(src, 30, 5.875, self.tmp / "c.flac")       # all silence
        self.assertAlmostEqual(self.seconds_of(a), 8.0, delta=0.06)
        for f in (b, c):
            self.assertAlmostEqual(self.seconds_of(f), 5.875, delta=0.06)

    def film(self, chain, soundtrack=True):
        pic = make_picture(self.tmp / "uploads" / "p.png")
        clips = [{"title": t, "seconds": s, "refs": [str(pic)],
                  "sections": {"summary": "[reference generation] a", "keep": "", "sound": "", "shot": "[Shot 1] At 00:00.000, <Picture 1>."}}
                 for t, s in (("one", 8), ("two", 6))]
        d = {"name": "f", "refs": [{"path": str(pic), "kind": "image", "role": "P"}], "clips": clips,
             "shared": {"subjects": "", "music": ""}, "size": "preview", "seed": 5, "chain": chain}
        if soundtrack:
            d["soundtrack"] = {"path": str(self.track()), "name": "song.wav"}
        return cr.start_film(self.comfy, d, {})

    def graphs(self, film):
        return [json.loads((cr.RUNS / p / "graph_api.json").read_text(encoding="utf8")) for p in film["parts"]]

    def test_a_chained_film_locks_its_piece_into_every_clip_after_the_chain_nodes(self):
        film = self.film(chain=True)
        for i, g in enumerate(self.graphs(film), 1):
            node = g["2061"]
            self.assertEqual(node["class_type"], "GeiruAudioSplitter")
            self.assertEqual(node["inputs"]["audio_file"], f"up_{film['id']}_sound{i:02d}.flac")
            self.assertEqual(node["inputs"]["latent"], ["3020", 0])             # what the sampler got before
            self.assertEqual(g["124"]["inputs"]["latent_image"], ["2061", 4])
            self.assertEqual(node["inputs"]["shot_number"], ["2060", 0])        # the piece is its own one-clip file
            self.assertEqual(round(node["inputs"]["clip_seconds"] * 24), g[director.N_R2V]["inputs"]["length"])
        self.assertTrue((cr.RUNS / film["id"] / f"{film['id']}_sound02.flac").is_file())

    def test_separate_clips_get_it_too_and_a_film_without_one_is_untouched(self):
        for g in self.graphs(self.film(chain=False)):
            self.assertEqual(g["124"]["inputs"]["latent_image"], ["2061", 4])
        for g in self.graphs(self.film(chain=True, soundtrack=False)):
            self.assertNotIn("2061", g)

    def test_a_missing_soundtrack_file_is_said_plainly(self):
        with self.assertRaisesRegex(ValueError, "soundtrack file is missing"):
            cr.soundtrack_of({"soundtrack": {"path": str(self.tmp / "uploads" / "gone.wav")}})
        self.assertIsNone(cr.soundtrack_of({}))


class RepoBox(Sandbox):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(updates, "STATE", self.tmp / "updates.json")
        p.start()
        self.addCleanup(p.stop)

    def repo(self, name):
        d = self.tmp / name
        d.mkdir()
        run = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d, check=True,
                                        capture_output=True)
        run("init", "-q")
        (d / "a.txt").write_text("1")
        run("add", "a.txt")
        run("commit", "-qm", "one")
        return d, run


class Updates(RepoBox):
    def test_a_checkout_is_behind_only_when_its_source_has_a_commit_it_lacks(self):
        src, commit = self.repo("source")
        here = self.tmp / "custom_nodes" / "pack"
        here.parent.mkdir()
        subprocess.run(["git", "clone", "-q", str(src), str(here)], check=True, capture_output=True)
        self.assertFalse(updates.check_git(here)["behind"])
        (src / "a.txt").write_text("2")
        commit("commit", "-qam", "two")
        got = updates.check_git(here)
        self.assertTrue(got["behind"])
        self.assertNotEqual(got["current"], got["latest"])

    def test_one_failure_does_not_stop_the_rest_and_the_page_gets_only_what_is_behind(self):
        ok = lambda: {"kind": "nodes", "name": "a", "url": "u", "current": "1", "latest": "1", "behind": False}
        old = lambda: {"kind": "model", "name": "b", "url": "u", "current": "1", "latest": "2", "behind": True}

        def broken():
            raise RuntimeError("no network")
        with mock.patch.object(updates, "targets", lambda comfy_dir=None: [("a", ok), ("x", broken), ("b", old)]):
            state = updates.check()
        self.assertEqual([i["name"] for i in state["items"]], ["a", "b"])
        self.assertEqual(state["failed"], [{"name": "x", "why": "no network"}])
        view = updates.view()
        self.assertEqual([i["name"] for i in view["behind"]], ["b"])
        self.assertEqual(view["watched"], 2)
        self.assertGreater(view["checked_at"], 0)

    def test_nothing_checked_yet_reads_as_never(self):
        self.assertEqual(updates.view(), {"checked_at": 0, "behind": [], "watched": 0, "failed": [], "snoozed": [],
                                          "history": [], "job": None})

    def test_a_snoozed_item_is_not_mentioned_until_woken(self):
        old = lambda: {"kind": "model", "name": "b", "url": "u", "current": "1", "latest": "2", "behind": True}
        with mock.patch.object(updates, "targets", lambda comfy_dir=None: [("b", old)]):
            updates.check()
        updates.snooze("b", 7)
        self.assertEqual((updates.view()["behind"], [z["name"] for z in updates.view()["snoozed"]]), ([], ["b"]))
        updates.snooze("b", 0)
        self.assertEqual([i["name"] for i in updates.view()["behind"]], ["b"])


class FakeHooks(updates.Hooks):
    def __init__(self, ok=True, busy=""):
        self.ok, self.why, self.restarts, self.paused = ok, busy, 0, []

    def busy(self): return self.why
    def pause(self, on): self.paused.append(on)
    def restart_comfy(self, say): self.restarts += 1
    def test_nodes(self, say): return [{"name": "A short test clip renders", "ok": self.ok, "detail": ""}]
    def test_model(self, lms_id, say): return [{"name": "The model answers", "ok": self.ok, "detail": lms_id or ""}]


class UpdateNow(RepoBox):
    """Update now: take the new version, test it, keep it or go straight back."""

    def setUp(self):
        super().setUp()
        self.src, self.commit = self.repo("source")
        self.here = self.tmp / "custom_nodes" / "pack"
        self.here.parent.mkdir()
        subprocess.run(["git", "clone", "-q", str(self.src), str(self.here)], check=True, capture_output=True)
        (self.src / "a.txt").write_text("2")
        self.commit("commit", "-qam", "two")
        p = mock.patch.object(updates, "places", lambda comfy_dir=None: {"pack": {"how": "git", "path": self.here}})
        p.start()
        self.addCleanup(p.stop)
        updates.check()

    def head(self, d):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=d, capture_output=True, text=True).stdout.strip()

    def test_an_update_that_passes_its_tests_is_kept_and_can_be_rolled_back(self):
        before, hooks = self.head(self.here), FakeHooks()
        job = updates.run("update", "pack", None, hooks, say=lambda s: None)
        self.assertEqual((job["status"], [t["ok"] for t in job["tests"]]), ("done", [True]))
        self.assertEqual(self.head(self.here), self.head(self.src))
        self.assertEqual((hooks.restarts, hooks.paused), (1, [True, False]))          # the queue was held meanwhile
        v = updates.view()
        self.assertEqual((v["behind"], v["history"][0]["status"], v["history"][0]["can_rollback"]), ([], "ok", True))
        job = updates.run("rollback", "pack", None, hooks, say=lambda s: None)
        self.assertEqual(job["status"], "done")
        self.assertEqual(self.head(self.here), before)
        v = updates.view()                               # the version rolled back is not offered again...
        self.assertEqual((v["behind"], [z["name"] for z in v["snoozed"]], v["history"][0]["status"]),
                         ([], ["pack"], "rolled back"))
        self.assertFalse(v["history"][0]["can_rollback"])
        (self.src / "a.txt").write_text("3")
        self.commit("commit", "-qam", "three")
        updates.check()                                  # ...but a newer one is
        self.assertEqual([i["name"] for i in updates.view()["behind"]], ["pack"])

    def test_a_failed_test_puts_the_version_before_back(self):
        before, hooks = self.head(self.here), FakeHooks(ok=False)
        job = updates.run("update", "pack", None, hooks, say=lambda s: None)
        self.assertEqual(job["status"], "error")
        self.assertIn("version before is back", job["error"])
        self.assertEqual(self.head(self.here), before)
        self.assertEqual(hooks.restarts, 2)                                          # once updated, once back
        v = updates.view()
        self.assertEqual((v["history"][0]["status"], v["history"][0]["can_rollback"], v["behind"]), ("went back", False, []))

    def test_nothing_is_touched_while_something_is_rendering(self):
        before = self.head(self.here)
        with self.assertRaisesRegex(RuntimeError, "rendering"):
            updates.run("update", "pack", None, FakeHooks(busy="ComfyUI is rendering."), say=lambda s: None)
        self.assertEqual(self.head(self.here), before)

    def test_a_model_is_swapped_only_after_its_checksum_matches_and_the_old_copy_goes_back(self):
        folder = self.tmp / "models" / "pub" / "Repo-GGUF"
        folder.mkdir(parents=True)
        (folder / "m.gguf").write_bytes(b"old")
        (folder / "same.gguf").write_bytes(b"same")
        import hashlib
        sha = lambda b: hashlib.sha256(b).hexdigest()
        fetch = lambda url, dst, say=None: pathlib.Path(dst).write_bytes(b"new!")
        patches = [mock.patch.object(updates, "places", lambda comfy_dir=None: {"pub/Repo-GGUF": {"how": "model", "path": folder}}),
                   mock.patch.object(updates, "model_source", lambda repo: {"m.gguf": (4, sha(b"new!")), "same.gguf": (4, sha(b"same"))}),
                   mock.patch.object(updates, "download", fetch),
                   mock.patch.object(updates, "check", lambda comfy_dir=None: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        job = updates.run("update", "pub/Repo-GGUF", None, FakeHooks(), say=lambda s: None)
        self.assertEqual(job["status"], "done")
        self.assertEqual(((folder / "m.gguf").read_bytes(), (folder / "m.gguf.old").read_bytes()), (b"new!", b"old"))
        self.assertFalse((folder / "same.gguf.old").exists())                       # the same as the source: left alone
        self.assertEqual(updates.view()["history"][0]["old_kept"], 3)
        updates.run("rollback", "pub/Repo-GGUF", None, FakeHooks(), say=lambda s: None)
        self.assertEqual((folder / "m.gguf").read_bytes(), b"old")
        self.assertFalse(list(folder.glob("*.old")))
        with mock.patch.object(updates, "download", lambda url, dst, say=None: pathlib.Path(dst).write_bytes(b"bad")):
            job = updates.run("update", "pub/Repo-GGUF", None, FakeHooks(), say=lambda s: None)
        self.assertIn("checksum", job["error"])                                     # a wrong download never replaces it
        self.assertEqual(((folder / "m.gguf").read_bytes(), list(folder.glob("*.new"))), (b"old", []))
