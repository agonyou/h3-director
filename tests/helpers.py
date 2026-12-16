"""Shared test setup: a sandbox runs/ and drafts/ folder, synthetic videos made with ffmpeg, and fakes for ComfyUI and
the language model, so the tests never touch the real runs, the GPU or LM Studio."""
import contextlib
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import assets                      # noqa: E402
import comfy_runner as cr          # noqa: E402
import director                    # noqa: E402
import fidelity                    # noqa: E402
import video_rules as vr           # noqa: E402

FFMPEG = cr.ffmpeg_exe()
TMP = ROOT / "tests" / ".tmp"
_VIDEO_CACHE = TMP / "_videos"     # synthetic videos are made once per test run and reused
assets.LIBRARY = TMP / "assets.json"   # never the real asset library
TMP.mkdir(parents=True, exist_ok=True)
assets.LIBRARY.unlink(missing_ok=True)

SHOTS_2 = "[Shot 1] At 00:00.000, <Subject 1> walks across the yard.\n[Shot 2] At 00:03.000, <Subject 1> sits down by the door."
SUBJECTS = "<Subject 1> is a small brown dog named Rex, from <Picture 1>."
KEEP = "<Subject 1>: fully_preserved"


def secs_for(seconds):
    """How long H3 makes a clip asked to be `seconds` long."""
    return director.snap_length(seconds) / director.FPS


def make_video(name, seconds, size=(640, 352), fps=24, audio="tone", segments=None):
    """A synthetic clip. segments: [(kind, length)] with kind 'move' (moving test picture), 'move2' (another moving
    picture: a hard cut from 'move'), 'black' or 'still'. audio: 'tone', 'silent' or None (no sound track)."""
    _VIDEO_CACHE.mkdir(parents=True, exist_ok=True)
    segments = segments or [("move", seconds)]
    key = json.dumps([seconds, size, fps, audio, segments])
    out = _VIDEO_CACHE / f"{name}_{hashlib.md5(key.encode()).hexdigest()[:10]}.mp4"
    if out.is_file():
        return out
    w, h = size
    ins, parts = [], []
    for i, (kind, length) in enumerate(segments):
        src = {"move": f"testsrc2=s={w}x{h}:r={fps}:d={length}",
               "move2": f"testsrc2=s={w}x{h}:r={fps}:d={length}",
               "black": f"color=c=black:s={w}x{h}:r={fps}:d={length}",
               "still": f"color=c=0x4477aa:s={w}x{h}:r={fps}:d={length}"}[kind]
        ins += ["-f", "lavfi", "-i", src]
        post = ",negate,hue=h=140" if kind == "move2" else ""
        parts.append(f"[{i}:v]format=yuv420p{post},setsar=1[v{i}]")
    n = len(segments)
    fc = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]"
    cmd = [FFMPEG, "-v", "error", "-y", *ins]
    if audio:
        a = "sine=frequency=440:sample_rate=32000" if audio == "tone" else "anullsrc=r=32000:cl=stereo"
        cmd += ["-f", "lavfi", "-t", str(seconds), "-i", a]
    cmd += ["-filter_complex", fc, "-map", "[v]"]
    if audio:
        cmd += ["-map", f"{n}:a", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-r", str(fps), "-t", str(seconds), str(out)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr[-600:])
    return out


def make_picture(path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=128x128:d=1", "-frames:v", "1",
                    str(path)], capture_output=True, check=True)
    return path


class FakeComfy:
    """Answers /queue and /history like ComfyUI; records what was queued."""

    def __init__(self):
        self.queue_running, self.queue_pending, self.history, self.sent = [], [], {}, []

    def json(self, path):
        if path == "/queue":
            return {"queue_running": self.queue_running, "queue_pending": self.queue_pending}
        if path.startswith("/history/"):
            pid = path.split("/")[-1]
            return {pid: self.history[pid]} if pid in self.history else {}
        return {}

    def queue(self, graph, client_id="t"):
        pid = uuid.uuid4().hex
        self.sent.append((pid, graph))
        return pid


def fake_session(answer=None, raises=None):
    """Stands in for director.lm_session: yields an ask() that answers every check with `answer` ('yes', 'no', ...)
    or raises `raises`. It records every question."""
    calls = []

    @contextlib.contextmanager
    def session(comfy, model=None, doing=""):
        def ask(system, content, max_tokens, temperature=0.4):
            calls.append((system, content))
            if raises:
                raise raises
            text = content[0]["text"] if isinstance(content, list) else str(content)
            ids = [line.split(":")[0].strip("- ").strip() for line in text.splitlines() if line.startswith("- ")]
            verdict = answer(ids) if callable(answer) else {i: answer or "yes" for i in ids}
            return {"checks": [{"id": i, "verdict": v,
                                "seen": "" if v != "no" else "A cat is sitting there instead of the dog.",
                                "frame": "1.0 s"} for i, v in verdict.items()]}
        ask.model = "fake/model"
        yield ask
    session.calls = calls
    return session


class Sandbox(unittest.TestCase):
    """Every test gets its own runs/ and drafts/ folders (inside the project, so frame paths stay relative), an
    empty queue, and no language model."""

    def setUp(self):
        self.tmp = TMP / uuid.uuid4().hex[:10]
        (self.tmp / "runs").mkdir(parents=True)
        (self.tmp / "drafts").mkdir()
        self.patches = [mock.patch.object(cr, "RUNS", self.tmp / "runs"),
                        mock.patch.object(cr, "DRAFTS", self.tmp / "drafts"),
                        mock.patch.object(cr, "COMFY_DIR", self.tmp / "comfy"),     # film chains save latents here
                        mock.patch.object(cr, "LOG", self.tmp / "logs" / "director.log"),   # never the real log
                        mock.patch.object(director, "SETTINGS", self.tmp / "settings.json"),  # nor the PC's settings
                        mock.patch.object(fidelity, "RUNS", self.tmp / "runs"),
                        mock.patch.object(fidelity, "LOG", self.tmp / "runs" / "fidelity_log.jsonl"),
                        mock.patch.object(director, "lm_models", lambda: []),
                        mock.patch.object(director, "lm_unload_all", lambda: None)]
        for p in self.patches:
            p.start()
        cr.JOBS.clear()
        cr.LAST_TURN.clear()
        cr._q.update(lm_running=None, lm_streak=0)
        self.comfy = FakeComfy()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        cr.JOBS.clear()
        cr.LAST_TURN.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- building records the way the app does
    def take(self, video=None, seconds=5.9, sections=None, owner="", status="done", **extra):
        rec = cr.new_waiting_run({"1": {"class_type": "X", "inputs": {}}}, "take", owner, kind="director",
                                 values={"seed": 7, "size": "preview", "seconds": seconds}, monitor=True,
                                 director={"name": "take", "seconds": seconds, "size": "preview", "refs": self.refs(),
                                           "sections": sections or self.sections()})
        if video:
            shutil.copyfile(video, cr.RUNS / rec["id"] / "take_00001-audio.mp4")
            rec["outputs"] = ["take_00001-audio.mp4"]
        rec.update(status=status, **extra)
        cr.save_run(rec)
        return rec

    def film(self, videos, seconds=None, sections=None, owner="", stitch=True):
        """A finished film of len(videos) clips (each clip's run holds its video), joined like the app joins them."""
        seconds = seconds or [5.9] * len(videos)
        clips = [{"title": f"{i + 1} · part {i + 1}", "seconds": s,
                  "sections": (sections[i] if sections else self.clip_sections())} for i, s in enumerate(seconds)]
        d = {"name": "film", "size": "preview", "seed": 7, "refs": self.refs(), "clips": clips,
             "shared": {"subjects": SUBJECTS, "music": "Soft piano."}}
        fid = f"{time.strftime('%Y%m%d-%H%M%S')}_film_{uuid.uuid4().hex[:4]}_film"
        (cr.RUNS / fid).mkdir()
        parts = []
        for i, v in enumerate(videos):
            rec = cr.new_waiting_run({}, f"film_clip{i + 1:02d}", owner, kind="director", film=fid, clip=i + 1,
                                     values={"seed": 7, "size": "preview", "seconds": seconds[i]})
            if v:
                shutil.copyfile(v, cr.RUNS / rec["id"] / f"clip{i + 1}_00001-audio.mp4")
                rec["outputs"] = [f"clip{i + 1}_00001-audio.mp4"]
            rec["status"] = "done"
            cr.save_run(rec)
            parts.append(rec["id"])
        frec = {"id": fid, "workflow": "film", "kind": "film", "owner": owner, "parts": parts, "status": "queued",
                "queued_at": time.time(), "outputs": [], "error": "", "values": {"seed": 7, "size": "preview",
                                                                                  "clips": len(parts)},
                "director": d, "monitor": True}
        cr.save_run(frec)
        if stitch and all(videos):
            frec = cr.update_film(frec)
        return cr.read_run(fid)

    def refs(self):
        pic = self.tmp / "uploads" / "rex.png"
        if not pic.is_file():
            make_picture(pic)
        return [{"path": str(pic), "kind": "image", "role": "Rex"}]

    def sections(self):
        return {"subjects": SUBJECTS, "summary": "A dog in a yard.", "keep": KEEP, "shot": SHOTS_2,
                "sound": "Birds and a soft breeze.", "music": "Soft piano."}

    def clip_sections(self):
        return {"summary": "A dog in a yard.", "keep": KEEP, "shot": SHOTS_2, "sound": "Birds and a soft breeze."}
