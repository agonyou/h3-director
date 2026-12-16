"""The shared GPU queue (comfy_runner): language-model jobs first but capped, renders take turns between people, and
ComfyUI only ever gets one job at a time."""
import time
from unittest import mock

from helpers import Sandbox, cr


class Queue(Sandbox):
    def render(self, owner, at):
        rec = cr.new_waiting_run({"1": {}}, f"r_{owner}", owner, estimate_min=2)
        rec["queued_at"] = at
        cr.save_run(rec)
        return rec["id"]

    def test_renders_take_turns_between_people(self):
        t = time.time()
        a1, a2, a3 = self.render("Ann", t), self.render("Ann", t + 1), self.render("Ann", t + 2)
        b1 = self.render("Bob", t + 3)
        order = [x["id"] for x in cr.queue_order()]
        self.assertEqual(order, [a1, b1, a2, a3])

    def test_whoever_had_the_gpu_last_waits(self):
        t = time.time()
        a1, b1 = self.render("Ann", t), self.render("Bob", t + 1)
        cr.LAST_TURN["ann"] = time.time()
        self.assertEqual([x["id"] for x in cr.queue_order()], [b1, a1])

    def test_names_are_matched_without_case(self):
        t = time.time()
        a1, a2, b1 = self.render("ann", t), self.render("Ann ", t + 1), self.render("Bob", t + 2)
        self.assertEqual([x["id"] for x in cr.queue_order()], [a1, b1, a2])

    def test_language_model_jobs_go_first(self):
        r = self.render("Ann", time.time() - 100)
        j = cr.add_lm_job("monitor", {"id": "x"}, "Bob", est=1)
        self.assertEqual([x["id"] for x in cr.queue_order()], [j, r])

    def test_view_says_when_my_job_would_start(self):
        self.render("Ann", time.time())
        v = cr.queue_view("Bob")
        self.assertEqual(len(v["items"]), 1)
        self.assertEqual(v["next_for_me"], 2.0)             # after Ann's 2-minute render
        self.assertEqual(v["people"], 1)

    def test_language_model_jobs_say_what_they_work_on(self):
        rec = cr.new_waiting_run({"1": {}}, "Biscuit_not_for_sale_v2", "Ann")
        cr.add_lm_job("monitor", {"id": rec["id"]}, "Ann")
        cr.add_lm_job("write", {"idea": "Two drifters meet at a dry well in the noon sun"}, "Bob")
        cr.add_lm_job("fix", {"title": "Biscuit v2 · clip 3: Walk-in"}, "Ann")
        cr.add_lm_job("monitor", {"id": "gone"}, "Ann")
        labels = [x["label"] for x in cr.queue_view()["items"] if x["type"] == "lm"]
        self.assertEqual(labels, ["Fidelity check · Biscuit not for sale v2", "Write prompt · Two drifters meet at a dry well in…",
                                  "Write a fix · Biscuit v2 · clip 3: Walk-in", "Fidelity check"])

    def test_forgotten_job(self):
        self.assertEqual(cr.job_view("nope")["status"], "gone")


class Dispatch(Sandbox):
    def setUp(self):
        super().setUp()
        self.ran = []
        p = mock.patch.object(cr, "_run_lm_job", lambda comfy, job: (self.ran.append(job["id"]),
                                                                    job.update(status="done"),
                                                                    cr._q.update(lm_running=None)))
        p.start()
        self.addCleanup(p.stop)

    def dispatch(self):
        cr.dispatch_once(self.comfy)
        time.sleep(0.05)                                     # the job thread

    def test_sends_one_render_when_comfy_is_idle(self):
        rid = cr.new_waiting_run({"1": {}}, "r", "Ann")["id"]
        self.dispatch()
        self.assertEqual(len(self.comfy.sent), 1)
        rec = cr.read_run(rid)
        self.assertEqual(rec["status"], "queued")
        self.assertTrue(rec["prompt_id"])

    def test_waits_while_comfy_is_busy(self):
        cr.new_waiting_run({"1": {}}, "r", "Ann")
        self.comfy.queue_running = [[0, "other"]]
        self.dispatch()
        self.assertEqual(self.comfy.sent, [])

    def test_waits_after_a_send_until_comfy_lists_it(self):
        cr.new_waiting_run({"1": {}}, "r", "Ann")
        cr.new_waiting_run({"1": {}}, "r2", "Bob")
        self.dispatch()
        self.dispatch()                                      # ComfyUI's queue still looks empty: don't send another
        self.assertEqual(len(self.comfy.sent), 1)

    def test_language_model_jobs_are_capped_at_two_in_a_row_while_renders_wait(self):
        cr.new_waiting_run({"1": {}}, "r", "Ann")
        jobs = [cr.add_lm_job("write", {}, "Bob") for _ in range(3)]
        self.dispatch()
        self.dispatch()
        self.assertEqual(self.ran, jobs[:2])
        self.dispatch()                                      # the third waits: the render goes now
        self.assertEqual(self.ran, jobs[:2])
        self.assertEqual(len(self.comfy.sent), 1)

    def test_a_failed_send_is_an_error_not_a_hang(self):
        rid = cr.new_waiting_run({"1": {}}, "r", "Ann")["id"]
        with mock.patch.object(self.comfy, "queue", side_effect=RuntimeError("ComfyUI said no")):
            self.dispatch()
        rec = cr.read_run(rid)
        self.assertEqual((rec["status"], rec["error"]), ("error", "ComfyUI said no"))
