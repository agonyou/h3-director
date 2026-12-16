"""Per-person drafts and names (comfy_runner)."""
from helpers import Sandbox, cr

BOARD = {"cards": [{"key": "k1", "run": "r1", "image": "runs/r1/board_00001_.png"}]}


class Drafts(Sandbox):
    def test_names_are_cleaned(self):
        self.assertEqual(cr.clean_name("  Ann <script>  Lee "), "Ann script Lee")
        self.assertEqual(cr.name_key("ANN"), cr.name_key("ann"))
        self.assertLessEqual(len(cr.clean_name("x" * 100)), 24)

    def test_each_person_has_their_own_draft(self):
        cr.draft_put({"idea": "ann's idea"}, owner="Ann")
        cr.draft_put({"idea": "bob's idea"}, owner="Bob")
        self.assertEqual(cr.draft_get(owner="ann")["draft"]["idea"], "ann's idea")
        self.assertEqual(cr.draft_get(owner="Bob")["draft"]["idea"], "bob's idea")
        self.assertEqual(cr.people_names(), ["Ann", "Bob"])

    def test_work_stream_complete_accept_publish(self):
        cur = lambda who: cr.draft_get(owner=who)["draft"]
        refs = [{"path": "uploads/d.jpg", "kind": "image", "labels": "Dog, side"}]
        cr.draft_put({"idea": "a dog in a vest", "name": "Vest dog", "refs": refs, "storyboard": BOARD}, owner="Ann")
        self.assertEqual((cur("Ann")["status"], cur("Ann")["version"]), ("draft", 1))
        with self.assertRaises(ValueError):                         # only the reviewer accepts
            cr.draft_stage("accept", "Ann")
        cr.draft_stage("complete", "Ann")
        self.assertTrue(cr.is_reviewer("captain_demo"))            # the owner, by default
        self.assertEqual([d["name"] for d in cr.to_review()], ["Ann"])
        with self.assertRaises(ValueError):                         # a send-back needs a note
            cr.draft_stage("send_back", "Captain_Demo", of="Ann")
        cr.draft_stage("send_back", "Captain_Demo", of="Ann", note="Say he is a dog")
        self.assertEqual(cur("Ann")["status"], "draft")
        self.assertEqual(cur("Ann")["stage_log"][-1]["note"], "Say he is a dog")
        cr.draft_stage("complete", "Ann")
        cr.draft_stage("accept", "Captain_Demo", of="Ann")
        # a page autosave can't undo the accept, but a real edit takes it back to Draft
        cr.draft_put({**cur("Ann"), "status": "draft"}, owner="Ann")
        self.assertEqual(cur("Ann")["status"], "accepted")
        out = cr.draft_stage("publish", "Ann")
        pub = cr.published_list()
        self.assertEqual([(p["title"], p["version"], p["author"], p["accepted_by"]) for p in pub],
                         [("Vest dog", 1, "Ann", "Captain_Demo")])
        self.assertEqual(cr.published_get(out["published"]["id"])["draft"]["idea"], "a dog in a vest")
        # a new version: the published one stays
        cr.draft_stage("reopen", "Ann")
        self.assertEqual((cur("Ann")["status"], cur("Ann")["version"]), ("draft", 2))
        self.assertEqual(len(cr.published_list()), 1)
        # Bob can't touch Ann's draft; Start new resets the stage
        with self.assertRaises(ValueError):
            cr.draft_stage("complete", "Bob", of="Ann")
        cr.draft_put({"idea": "new"}, owner="Ann", fresh=True)
        self.assertEqual((cur("Ann")["status"], cur("Ann")["version"], cur("Ann")["stage_log"]), ("draft", 1, []))

    def test_edit_after_complete_goes_back_to_draft(self):
        cr.draft_put({"idea": "one", "storyboard": BOARD}, owner="Ann")
        cr.draft_stage("complete", "Ann")
        cr.draft_put({"idea": "one, changed", "storyboard": BOARD}, owner="Ann")
        d = cr.draft_get(owner="Ann")["draft"]
        self.assertEqual(d["status"], "draft")
        self.assertEqual(d["stage_log"][-1]["action"], "edited")

    def test_complete_needs_the_storyboard(self):
        film = {"clips": [{"title": "a"}, {"title": "b"}], "shared": {}}
        cr.draft_put({"idea": "two clips", "pmode": "scenes", "film": film}, owner="Ann")
        with self.assertRaisesRegex(ValueError, "0 of 2 stills"):
            cr.draft_stage("complete", "Ann")
        cr.draft_put({"idea": "two clips", "pmode": "scenes", "film": film, "storyboard": BOARD}, owner="Ann")
        with self.assertRaisesRegex(ValueError, "1 of 2 stills"):
            cr.draft_stage("complete", "Ann")
        two = {"cards": BOARD["cards"] + [{"key": "k2", "run": "r2", "image": "runs/r2/b.png"}]}
        cr.draft_put({"idea": "two clips", "pmode": "scenes", "film": film, "storyboard": two}, owner="Ann")
        cr.draft_stage("complete", "Ann")
        self.assertEqual(cr.to_review()[0]["board"], ["runs/r1/board_00001_.png", "runs/r2/b.png"])
        # a new still for the storyboard is not an edit of the work: it stays complete
        cr.draft_put({"idea": "two clips", "pmode": "scenes", "film": film,
                      "storyboard": {"cards": two["cards"], "made": 9}}, owner="Ann")
        self.assertEqual(cr.draft_get(owner="Ann")["draft"]["status"], "complete")

    def test_archive_is_for_the_reviewer(self):
        cr.draft_put({"idea": "x", "name": "X", "pmode": "still"}, owner="Ann")
        for step, who in (("complete", "Ann"), ("accept", "Captain_Demo"), ("publish", "Captain_Demo")):
            cr.draft_stage(step, who, of="Ann")
        pid = cr.published_list()[0]["id"]
        with self.assertRaises(ValueError):
            cr.published_archive(pid, "Ann")
        cr.published_archive(pid, "Captain_Demo")
        self.assertEqual(cr.published_list(), [])
        self.assertEqual(len(cr.published_list(include_archived=True)), 1)

    def test_snapshot_when_a_reason_is_given(self):
        cr.draft_put({"idea": "one", "storyboard": BOARD}, owner="Ann")
        cr.draft_put({"idea": "two"}, why="before a render", owner="Ann")
        hist = cr.draft_get(owner="Ann")["history"]
        self.assertTrue(any(h["why"] == "before a render" and h["idea"] == "two" for h in hist))
        snap = cr.draft_get(hist[0]["id"], owner="Ann")
        self.assertIn(snap["idea"], ("one", "two"))

    def test_same_content_is_not_snapshotted_twice(self):
        cr.draft_put({"idea": "same"}, why="a", owner="Ann")
        cr.draft_put({"idea": "same"}, why="b", owner="Ann")
        self.assertEqual(len(cr.draft_get(owner="Ann")["history"]), 1)

    def test_old_drafts_only_when_asked(self):
        (cr.DRAFTS / "history").mkdir(parents=True)
        (cr.DRAFTS / "history" / "20260101-000000_abcd.json").write_text('{"idea": "old", "updated": 1}', encoding="utf8")
        self.assertEqual(cr.draft_get(owner="Ann")["history"], [])
        self.assertEqual(cr.draft_get(owner="Ann", old_too=True)["history"][0]["id"], "old/20260101-000000_abcd.json")
