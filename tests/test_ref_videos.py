"""Reference videos reach the model trimmed and no larger than the clip (whole phone videos stalled ComfyUI)."""
import unittest
from unittest import mock

import helpers  # noqa: F401  (sandboxes the asset library)
import director


class FakeComfy:
    def upload(self, p):
        return p.name


def loaders(n, size="preview", dims=(854, 480)):
    refs = [{"path": "a.jpg", "kind": "image", "role": "her"}] + \
           [{"path": f"v{i}.mp4", "kind": "video", "role": f"move {i}"} for i in range(n)]
    with mock.patch.object(director, "video_size", return_value=dims):
        g = director.build_graph(FakeComfy(), refs, "p", size, 15, seed=7)
    return [v["inputs"] for v in g.values() if v["class_type"] == "VHS_LoadVideoPath"]


class RefVideos(unittest.TestCase):
    def test_the_videos_share_a_budget_in_valid_lengths(self):
        for n in (1, 2, 3):
            got = loaders(n)
            self.assertEqual(len(got), n)
            for v in got:
                self.assertEqual(v["frame_load_cap"] % 17, 5)                # a length H3 takes: 17k + 5
            self.assertLessEqual(sum(v["frame_load_cap"] for v in got), director.REF_VIDEO_SECONDS * director.FPS)
        self.assertGreater(loaders(1)[0]["frame_load_cap"], loaders(3)[0]["frame_load_cap"])

    def test_a_video_larger_than_the_clip_is_shrunk_and_a_small_one_left_alone(self):
        v = loaders(1)[0]
        self.assertLessEqual(v["custom_width"] * v["custom_height"], 640 * 352 * 1.05)
        self.assertAlmostEqual(v["custom_width"] / v["custom_height"], 854 / 480, delta=0.1)
        small = loaders(1, dims=(320, 180))[0]
        self.assertEqual((small["custom_width"], small["custom_height"]), (0, 0))

    def test_the_accelerator_is_added_only_when_on_and_only_with_a_video(self):
        def graph(n_videos, on, **kw):
            refs = [{"path": "a.jpg", "kind": "image", "role": "her"}] + \
                   [{"path": f"v{i}.mp4", "kind": "video", "role": f"move {i}"} for i in range(n_videos)]
            with mock.patch.object(director, "video_size", return_value=None), \
                 mock.patch.object(director, "accel_on", return_value=on):
                return director.build_graph(FakeComfy(), refs, "p", "preview", 15, seed=7, **kw)
        self.assertNotIn("2050", graph(1, False))
        self.assertNotIn("2050", graph(0, True))                     # pictures only: it would do nothing
        self.assertNotIn("2050", graph(1, True, accel=False))        # film chains ask for none
        g = graph(1, True)
        self.assertEqual(g["2050"]["inputs"], {"model": ["5", 0], "preset": "Reference Cache Only"})
        self.assertEqual((g["121"]["inputs"]["model"], g["123"]["inputs"]["model"]), (["2050", 0], ["2050", 0]))

    def test_a_video_that_cannot_be_read_is_still_trimmed(self):
        v = loaders(2, dims=None)[0]
        self.assertEqual(v["frame_load_cap"], director.ref_video_frames(2))
        self.assertEqual((v["custom_width"], v["custom_height"]), (0, 0))
