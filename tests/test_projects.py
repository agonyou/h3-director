"""Closing a project puts the draft and the runs made so far away together; reopening brings them back."""
import time
import unittest

from helpers import Sandbox, cr


class Projects(Sandbox):
    def ids(self, who, is_open=(), at_pc=False):
        runs, projects = cr.runs_for(who, 40, is_open, at_pc)
        return [r["id"] for r in runs], projects

    def test_close_puts_runs_and_draft_away_and_reopen_brings_them_back(self):
        cr.draft_put({"idea": "a dog in a vest"}, owner="Ann")
        old = self.take(owner="Ann")
        bob = self.take(owner="Bob")
        p = cr.project_close("Ann", "  Vest   dog ")
        self.assertEqual(p["name"], "Vest dog")
        time.sleep(0.02)
        new = self.take(owner="Ann")

        ids, projects = self.ids("ann")                       # names are case-insensitive
        self.assertEqual(sorted(ids), sorted([new["id"], bob["id"]]))
        self.assertEqual([(x["name"], x["runs"]) for x in projects], [("Vest dog", 1)])
        runs, _ = cr.runs_for("Ann", 40, [p["id"]])
        self.assertEqual({r["id"]: r.get("_project") for r in runs},
                         {new["id"]: None, bob["id"]: None, old["id"]: p["id"]})
        self.assertEqual(sorted(self.ids("Bob")[0]), sorted([old["id"], new["id"], bob["id"]]))   # Bob's view is his own
        self.assertTrue((cr.RUNS / old["id"] / "run.json").is_file())                             # nothing moved

        out = cr.project_reopen("Ann", p["id"])
        self.assertEqual(out["draft"]["idea"], "a dog in a vest")
        ids, projects = self.ids("Ann")
        self.assertEqual((len(ids), projects), (3, []))

    def test_each_run_belongs_to_the_first_project_closed_after_it(self):
        a = self.take(owner="Ann")
        p1 = cr.project_close("Ann", "one")
        time.sleep(0.02)
        b = self.take(owner="Ann")
        p2 = cr.project_close("Ann", "two")
        runs, projects = cr.runs_for("Ann", 40, [p1["id"], p2["id"]])
        self.assertEqual({r["id"]: r["_project"] for r in runs}, {a["id"]: p1["id"], b["id"]: p2["id"]})
        self.assertEqual([x["name"] for x in projects], ["two", "one"])
        cr.project_reopen("Ann", p1["id"])                    # its runs fall to the next project closed after them
        runs, _ = cr.runs_for("Ann", 40, [p2["id"]])
        self.assertEqual({r["_project"] for r in runs}, {p2["id"]})

    def test_a_film_counts_once_and_runs_before_names_are_the_pcs(self):
        self.film([None, None], owner="Ann", stitch=False)
        f = [r for r in cr.load_runs() if r.get("kind") == "film"][0]
        f["status"] = "done"
        cr.save_run(f)
        unowned = self.take()
        p = cr.project_close("Ann", "")
        self.assertTrue(p["name"].startswith("Project closed"))
        ids, projects = self.ids("Ann")
        self.assertEqual((ids, projects[0]["runs"]), ([unowned["id"]], 1))
        ids, projects = self.ids("Ann", at_pc=True)
        self.assertEqual((ids, projects[0]["runs"]), ([], 2))

    def test_close_needs_a_name_and_no_runs_in_flight(self):
        with self.assertRaises(ValueError):
            cr.project_close("")
        self.take(owner="Ann", status="running")
        with self.assertRaises(ValueError):
            cr.project_close("Ann", "busy")
        with self.assertRaises(ValueError):
            cr.project_reopen("Ann", "nope")
        self.assertEqual(cr.projects_of("Ann"), [])


if __name__ == "__main__":
    unittest.main()
