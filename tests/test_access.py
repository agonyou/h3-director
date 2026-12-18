"""What one visitor can do to another's pictures and runs through the page's routes (the audit's access findings)."""
import http.server
import pathlib
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from routes import Routes, FakeComfy, cr, assets, privacy


class Access(Routes):
    # ------------------------------------------------------------ a draft never opens someone else's file
    def test_naming_someones_upload_in_your_draft_does_not_open_it(self):
        self.pic("ann.png", "Ann", role="Ann's face")
        draft = {"draft": {"refs": [{"path": "uploads/ann.png", "kind": "image", "role": "mine now"}]}}
        self.assertEqual(self.call("GET", "/api/file?path=uploads/ann.png", who="Bob")[0], 404)
        self.assertEqual(self.call("POST", "/api/director/draft", draft, who="Bob")[0], 200)
        privacy.forget_shared()
        self.assertEqual(self.call("GET", "/api/file?path=uploads/ann.png", who="Bob")[0], 404)
        self.assertEqual(self.call("GET", "/api/file?path=uploads/ann.png", who="Ann")[0], 200)
        entry = assets.load()["uploads/ann.png"]
        self.assertEqual((entry["by"], entry["role"]), ("Ann", "Ann's face"))      # not handed over, not renamed

    def test_naming_someones_run_in_your_draft_does_not_open_it(self):
        rid = self.take("Ann")
        self.call("POST", "/api/director/draft", {"draft": {"idea": f"runs/{rid}/out.mp4"}}, who="Bob")
        privacy.forget_shared()
        self.assertEqual(self.call("GET", f"/api/source?id={rid}", who="Bob")[0], 400)

    def test_a_draft_still_shares_what_its_owner_could_see(self):
        self.pic("shared.png", "Ann")
        self.pic("bob.png", "Bob")
        self.publish("uploads/shared.png")
        refs = [{"path": "uploads/shared.png", "kind": "image"}, {"path": "uploads/bob.png", "kind": "image", "role": "Bob"}]
        self.call("POST", "/api/director/draft", {"draft": {"refs": refs}}, who="Bob")
        (self.tmp / "drafts" / "published" / "p1.json").unlink()       # the version is withdrawn: the draft keeps it open
        privacy.forget_shared()
        self.assertEqual(self.call("GET", "/api/file?path=uploads/shared.png", who="Bob")[0], 200)
        self.call("POST", "/api/director/draft", {"draft": {"refs": refs, "idea": "saved again"}}, who="Bob")
        privacy.forget_shared()
        self.assertEqual(self.call("GET", "/api/file?path=uploads/shared.png", who="Bob")[0], 200)
        self.assertEqual(assets.load()["uploads/shared.png"]["by"], "Ann")

    def test_a_draft_saved_before_this_check_keeps_sharing(self):
        self.pic("old.png", "Ann")
        d = self.tmp / "drafts" / "people" / "bob"
        d.mkdir(parents=True)
        (d / "current.json").write_text('{"refs": [{"path": "uploads/old.png"}]}', encoding="utf8")
        self.assertTrue(privacy.can_see(self.tmp / "uploads" / "old.png", "Bob"))

    def test_owner_of_an_entry_is_set_once(self):
        f = self.pic("ann.png", "Ann")
        assets.update(f, "Bob", role="x")
        assets.remember([{"path": str(f), "role": "y"}], "Bob")
        self.assertEqual(assets.load()["uploads/ann.png"]["by"], "Ann")
        g = self.pic("legacy.png", "drafts")                         # read from old drafts: the first real owner takes it
        assets.update(g, "Bob", role="x")
        self.assertEqual(assets.load()["uploads/legacy.png"]["by"], "Bob")

    # ------------------------------------------------------------ run ids and picture paths from the page
    def test_uses_lists_only_runs_you_may_open(self):
        self.pic("shared.png", "Ann")
        self.publish("uploads/shared.png")
        for owner in ("Ann", "Bob"):
            r = cr.read_run(self.take(owner))
            r["director"]["refs"] = [{"path": "uploads/shared.png", "kind": "image"}]
            cr.save_run(r)
        s, r = self.call("GET", "/api/refs/uses?root=uploads/shared.png", who="Bob")
        self.assertEqual([x["owner"] for x in r["uses"]], ["Bob"])

    def test_someone_elses_run_cannot_be_retaken_fixed_or_redone(self):
        rid = self.take("Ann")
        before = len(list((self.tmp / "runs").iterdir()))
        for path, body in (("/api/director/retake", {"id": rid}), ("/api/director/fix", {"id": rid, "problem": "x"}),
                           ("/api/director/film/redo", {"film": rid, "clip": 1})):
            s, r = self.call("POST", path, body, who="Bob")
            self.assertEqual((s, r.get("error")), (400, "That is not yours to open"), path)
        self.assertEqual(len(list((self.tmp / "runs").iterdir())), before)

    def test_someone_elses_picture_cannot_be_rendered_or_reworked(self):
        self.pic("ann.png", "Ann")
        secs = {"shot": "[Shot 1] At 00:00.000, <Subject 1> waves.", "subjects": "<Subject 1> from <Picture 1>."}
        refs = [{"path": "uploads/ann.png", "kind": "image"}]
        for path, body in (("/api/director/render", {"name": "b", "refs": refs, "sections": secs}),
                           ("/api/director/still", {"from": "shot", "refs": refs, "sections": secs}),
                           ("/api/director/still", {"preview": True, "refs": refs, "sections": secs}),
                           ("/api/director/write", {"refs": refs, "idea": "x"}),
                           ("/api/refs/make", {"base": "uploads/ann.png", "kind": "view", "views": ["close"], "preview": True}),
                           ("/api/refs/make", {"base": str(self.tmp / "uploads" / "ann.png"), "kind": "view", "views": ["close"]}),
                           ("/api/director/render", {"name": "b", "refs": [{"path": str(self.tmp / ".director_password"),
                                                                           "kind": "image"}], "sections": secs})):
            s, r = self.call("POST", path, body, who="Bob")
            self.assertEqual(s, 400, (path, r))
            self.assertIn("not yours to use", r["error"], path)
        self.assertEqual(FakeComfy.sent, [])
        self.assertEqual(list((self.tmp / "runs").glob("*/run.json")), [])

    def test_your_own_pictures_and_plain_words_pass(self):
        self.pic("bob.png", "Bob")
        body = {"refs": [{"path": "uploads/bob.png", "kind": "image"}], "idea": "/ a slash is not a path",
                "sections": {"shot": "C:/ is where he keeps it. uploads are fun", "subjects": "../ dots"}}
        h = self.H.__new__(self.H)
        h.headers = {"X-Director-Who": "Bob"}
        self.assertIs(h.see_paths(body), body)

    # ------------------------------------------------------------ ComfyUI's input folder
    def test_view_shows_only_what_a_saved_workflow_starts_with(self):
        (self.tmp / "workflows" / "w.json").write_text(
            '{"1": {"class_type": "LoadImage", "inputs": {"image": "start.png"}}}', encoding="utf8")
        self.assertEqual(self.call("GET", "/api/view?filename=start.png", who="Bob")[0], 200)
        FakeComfy.sent.clear()
        for name in ("20261217-101530_ann_face.png", "ann_take_00001.mp4%20%5Boutput%5D"):
            self.assertEqual(self.call("GET", "/api/view?filename=" + name, who="Bob")[0], 404)
        self.assertEqual(self.call("GET", "/api/view?filename=start.png&subfolder=..", who="Bob")[0], 404)
        self.assertEqual(FakeComfy.sent, [])

    # ------------------------------------------------------------ uploads are media, and served as files
    def test_a_web_page_cannot_be_uploaded(self):
        s, r = self.call("POST", "/api/upload?name=look.html", b"<script>alert(1)</script>", who="Bob")
        self.assertEqual(s, 400)
        self.assertEqual([p.name for p in (self.tmp / "uploads").iterdir()], [])
        self.assertEqual(self.call("POST", "/api/upload?name=ok.png", b"\x89PNG ok", who="Bob")[0], 200)

    def test_a_page_already_in_uploads_is_handed_over_as_a_download(self):
        (self.tmp / "uploads" / "old.html").write_bytes(b"<script>alert(1)</script>")
        (self.tmp / "uploads" / "old.svg").write_bytes(b"<svg onload='alert(1)'/>")
        self.pic("ok.png", "")
        for name in ("old.html", "old.svg"):
            s, head, _ = self.call("GET", f"/api/file?path=uploads/{name}", who="Boss", raw=True)
            self.assertEqual(s, 200)
            self.assertIn("Content-Type: application/octet-stream", head)
            self.assertIn("Content-Disposition: attachment", head)
        s, head, _ = self.call("GET", "/api/file?path=uploads/ok.png", who="Boss", raw=True)
        self.assertIn("Content-Type: image/png", head)
        self.assertNotIn("attachment", head)
        self.assertIn("X-Content-Type-Options: nosniff", head)

    # ------------------------------------------------------------ changing takes ownership, not sight
    def test_a_published_picture_is_changed_only_by_its_owner(self):
        f = self.pic("dog.png", "Ann", role="Rex")
        self.pic("bob.png", "Bob", role="B")
        self.publish("uploads/dog.png")
        for path, body in (("/api/refs/about", {"path": "uploads/dog.png", "role": "Bob's"}),
                           ("/api/refs/forget", {"path": "uploads/dog.png"}),
                           ("/api/refs/combine", {"into": "uploads/bob.png", "roots": ["uploads/dog.png"]})):
            s, r = self.call("POST", path, body, who="Bob")
            self.assertEqual((s, r.get("error")), (400, "That picture is not yours to change"), path)
        s, r = self.call("POST", "/api/refs/forget_many", {"roots": ["uploads/dog.png"]}, who="Bob")
        self.assertEqual((r["deleted"], len(r["skipped"])), ([], 1))
        self.assertTrue(f.is_file())
        self.assertEqual(assets.load()["uploads/dog.png"]["role"], "Rex")
        self.assertEqual(self.call("POST", "/api/refs/about", {"path": "uploads/dog.png", "role": "Rexy"}, who="Ann")[0], 200)
        self.assertEqual(self.call("POST", "/api/refs/about", {"path": "uploads/dog.png", "role": "PC"}, tunnel=False)[0], 200)
        self.assertEqual(assets.load()["uploads/dog.png"]["by"], "Ann")

    def test_a_picture_nobody_owns_is_the_reviewers_to_change(self):
        self.pic("old.png", "")
        self.publish("uploads/old.png")
        self.assertEqual(self.call("POST", "/api/refs/about", {"path": "uploads/old.png", "role": "x"}, who="Bob")[0], 400)
        self.assertEqual(self.call("POST", "/api/refs/about", {"path": "uploads/old.png", "role": "x"}, who="Boss")[0], 200)

    # ------------------------------------------------------------ fidelity marks
    def checked(self, owner):
        return self.take(owner, fidelity={"status": "done", "checks": [
            {"id": "c1", "kind": "subject", "status": "open", "verdict": "no", "text": "the dog is missing"}]})

    def test_a_mark_goes_to_the_run_that_was_checked(self):
        ann, bob = self.checked("Ann"), self.checked("Bob")
        s, r = self.call("POST", "/api/fidelity/mark", {"id": bob, "run": ann, "check": "c1", "status": "dismissed"}, who="Bob")
        self.assertEqual(s, 403)
        self.assertEqual(cr.read_run(ann)["fidelity"]["checks"][0]["status"], "open")
        self.assertEqual(self.call("POST", "/api/fidelity/mark", {"id": bob, "check": "c1", "status": "dismissed"}, who="Bob")[0], 200)
        self.assertEqual(cr.read_run(bob)["fidelity"]["checks"][0]["status"], "dismissed")

    def test_a_films_own_clip_can_be_marked(self):
        clip = self.checked("Bob")
        film = self.take("Bob", parts=[clip], fidelity={"status": "done", "checks": []})
        s, r = self.call("POST", "/api/fidelity/mark", {"id": film, "run": clip, "check": "c1", "status": "dismissed"}, who="Bob")
        self.assertEqual(s, 200, r)
        self.assertEqual(cr.read_run(clip)["fidelity"]["checks"][0]["status"], "dismissed")

    # ------------------------------------------------------------ links
    def inside(self):
        class Inside(http.server.BaseHTTPRequestHandler):
            hits = []

            def do_GET(self):
                Inside.hits.append(self.path)
                b = b"\x89PNG inside"
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), Inside)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}/pic.png", Inside.hits

    def test_a_visitor_cannot_link_into_this_network(self):
        url, hits = self.inside()
        for u in (url, url.replace("127.0.0.1", "localhost"), "http://192.168.1.1/pic.png", "http://169.254.169.254/pic.png",
                  "http://[::1]/pic.png"):
            s, r = self.call("POST", "/api/director/link", {"url": u}, who="Bob")
            self.assertEqual(s, 400, u)
            self.assertIn("inside this network", r["error"], u)
        self.assertEqual(hits, [])
        self.assertEqual(list((self.tmp / "uploads").iterdir()), [])

    def test_a_link_fetched_at_the_pc_belongs_to_who_asked(self):
        url, hits = self.inside()
        s, r = self.call("POST", "/api/director/link", {"url": url}, who="Bob", tunnel=False)
        self.assertEqual(s, 200, r)
        self.assertEqual(assets.load()[r["path"]]["by"], "Bob")
        self.assertEqual(self.call("GET", f"/api/file?path={r['path']}", who="Ann")[0], 404)

    def test_a_name_that_changes_its_address_is_refused_at_the_connection(self):
        import director
        url, hits = self.inside()
        with mock.patch.object(director, "_public_link", lambda u: None):      # the first lookup said "public"
            s, r = self.call("POST", "/api/director/link", {"url": url}, who="Bob")
        self.assertEqual(s, 400, r)
        self.assertIn("inside this network", r["error"])
        self.assertEqual(hits, [])
        self.assertEqual(list((self.tmp / "uploads").iterdir()), [])

    def test_your_film_is_still_yours_to_fix_after_someone_elses_version(self):
        film = self.take("Ann", kind="film", parts=[])
        self.take("Bob", kind="film", parts=[], based_on=film)                 # Bob fixed a clip of Ann's published film
        mine = self.take("Ann", kind="film", parts=[], based_on=film)
        built_on = []
        with mock.patch.object(cr, "redo_film_clip", lambda comfy, base, *a, **k: built_on.append(base) or {"id": "new"}):
            s, r = self.call("POST", "/api/director/film/redo", {"film": film, "clip": 1}, who="Ann")
        self.assertEqual(s, 200, r)
        self.assertEqual(built_on, [mine])                                     # her newest, never Bob's

    def test_a_public_link_may_not_hand_over_to_a_private_address(self):
        import director
        with self.assertRaises(ValueError):
            director._PublicOnly().redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1:8188/view")


if __name__ == "__main__":
    unittest.main()
