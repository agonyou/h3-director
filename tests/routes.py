"""The Director's request handler (cmd_ui's class H) without a socket, on a throwaway data folder: requests are fed
to it in memory, as they would arrive through the tunnel or at the PC. Nothing contacts ComfyUI or LM Studio."""
import argparse
import hashlib
import http.client
import io
import json
import pathlib
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import comfy_runner as cr
import assets
import director
import fidelity
import privacy
import updates


class FakeComfy:
    sent = []

    def __init__(self, url):
        pass

    def req(self, path, data=None, headers=None, timeout=60):
        FakeComfy.sent.append(path)
        return b"bytes from ComfyUI"

    def json(self, path, body=None):
        return {"queue_running": [], "queue_pending": []}

    def upload(self, p):
        FakeComfy.sent.append(f"upload {p}")
        return pathlib.Path(p).name

    def queue(self, g, cid):
        return "pid"


class _NoThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


class Routes(unittest.TestCase):
    """setUp gives self.tmp (the data folder, reviewer "Boss") and self.call(method, path, body, who=...)."""

    def setUp(self):
        self.tmp = tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        for mod, name, val in ((cr, "ROOT", tmp), (cr, "RUNS", tmp / "runs"), (cr, "UPLOADS", tmp / "uploads"),
                               (cr, "DRAFTS", tmp / "drafts"), (cr, "LOG", tmp / "logs" / "director.log"),
                               (cr, "COMFY_DIR", tmp / "comfy"), (cr, "WF_DIRS", [tmp / "workflows"]),
                               (assets, "ROOT", tmp), (assets, "LIBRARY", tmp / "assets.json"),
                               (director, "ROOT", tmp), (director, "UPLOADS", tmp / "uploads"),
                               (director, "SETTINGS", tmp / "settings.json"), (director, "lm_models", lambda: []),
                               (fidelity, "RUNS", tmp / "runs"), (fidelity, "LOG", tmp / "runs" / "fidelity_log.jsonl")):
            p = mock.patch.object(mod, name, val)
            p.start()
            self.addCleanup(p.stop)
        for d in ("runs", "uploads", "drafts", "workflows"):
            (tmp / d).mkdir()
        (tmp / "drafts" / "reviewers.txt").write_text("Boss\n", encoding="utf8")
        privacy._owners.clear()
        privacy.forget_shared()
        self.addCleanup(privacy._owners.clear)
        self.addCleanup(privacy.forget_shared)
        FakeComfy.sent.clear()
        got = {}

        class NoServer:
            def __init__(self, addr, handler):
                got["H"] = handler

            def serve_forever(self):
                pass

        with mock.patch.object(cr, "Comfy", FakeComfy), mock.patch.object(cr, "QuietServer", NoServer), \
                mock.patch.object(threading, "Thread", _NoThread), mock.patch.object(updates, "watch", lambda *a, **k: None), \
                mock.patch("builtins.print"):
            cr.cmd_ui(argparse.Namespace(server="http://127.0.0.1:9", lan=False, port=0))
        self.H = got["H"]
        pw = (tmp / ".director_password").read_text(encoding="utf8").strip()
        self.session = hashlib.sha256(b"director-session:" + pw.encode()).hexdigest()

    def call(self, method, path, body=None, who="", tunnel=True, raw=False):
        """One request. tunnel: with Cloudflare's header and a logged-in session, else as from the PC itself.
        Returns (status, json or bytes); raw: (status, header text, bytes)."""
        h = self.H.__new__(self.H)
        data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
        hdr = http.client.HTTPMessage()
        if tunnel:
            hdr["Cf-Connecting-IP"] = "203.0.113.7"
            hdr["Cookie"] = f"director={self.session}"
        if who:
            hdr["X-Director-Who"] = urllib.parse.quote(who)
        hdr["Content-Length"] = str(len(data))
        h.headers, h.path, h.command = hdr, path, method
        h.rfile, h.wfile = io.BytesIO(data), io.BytesIO()
        h.client_address, h.request_version, h.requestline = ("203.0.113.7", 1), "HTTP/1.1", f"{method} {path}"
        h.close_connection = True
        (h.do_GET if method == "GET" else h.do_POST)()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        status = int(head.split(b" ")[1])
        if raw:
            return status, head.decode("latin1"), payload
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload

    def pic(self, name, owner, **about):
        f = self.tmp / "uploads" / name
        f.write_bytes(b"\x89PNG " + name.encode())
        if owner:
            assets.update(f, owner, kind=director.kind_of(f) or "image", **about)
        return f

    def publish(self, *paths):
        d = self.tmp / "drafts" / "published"
        d.mkdir(exist_ok=True)
        (d / "p1.json").write_text(json.dumps({"id": "p1", "draft": {"refs": [{"path": p, "kind": "image"} for p in paths]}}),
                                   encoding="utf8")
        privacy.forget_shared()

    def take(self, owner, **more):
        r = cr.new_waiting_run({}, f"{owner}_take", owner, kind="director", values={"seed": 7},
                               director={"name": "take", "seconds": 5.9, "size": "preview", "refs": [],
                                         "sections": {"shot": "a shot", "subjects": ""}})
        r.update(status="done", **more)
        cr.save_run(r)
        return r["id"]
