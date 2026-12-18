"""Run any ComfyUI workflow (API format) with your own pictures, videos, prompts and seeds — from the command
line or from a web page.

  python comfy_runner.py list                                   # workflows it can run
  python comfy_runner.py inspect 12_loop_take3_wide             # what you can change in one
  python comfy_runner.py run 12_loop_take3_wide --set 9000=my_face.png --set seed=random --count 3
  python comfy_runner.py ui                                     # web page at http://127.0.0.1:8190

--set KEY=VALUE  (repeat it). KEY is "NODE.INPUT" (e.g. 2031.prompt), a node id when that node has one obvious
                 thing to change (9000 -> its picture), a node title ("Clown girl face"), or a kind: "seed",
                 "prompt", "width", "height", "length", "steps" — which sets every field of that kind.
                 VALUE: a file path for pictures/videos (uploaded for you), "random" for seeds,
                 "@notes.txt" to read text from a file, otherwise the value itself.
--count N        queue N runs, each with a new random seed (other values the same).

Workflows are looked up in workflows/ and workflows/api/ (name with or without .json), or give a path.
To add your own: in ComfyUI use Workflow > Export (API) and save the file into workflows/api/.
Every run is saved in runs/<time>_<workflow>/: the exact graph sent, the values you changed, and copies of
the outputs, so any run can be repeated or reused.

Needs only Python's standard library (any Python 3.9+). ComfyUI must be running (default 127.0.0.1:8188).
"""
import argparse
import copy
import json
import mimetypes
import os
import pathlib
import random
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Run as a script, this file is "__main__"; the modules that import comfy_runner (iterate, fidelity) must get THIS one,
# not a second copy with its own job list (an Iterate round queued there would never run).
if __name__ == "__main__":
    sys.modules.setdefault("comfy_runner", sys.modules[__name__])

import iterate
import refstudio
import privacy
import styles

ROOT = pathlib.Path(__file__).resolve().parent
WF_DIRS = [ROOT / "workflows" / "api", ROOT / "workflows"]
RUNS = ROOT / "runs"
UPLOADS = ROOT / "uploads"
COMFY_DIR = pathlib.Path(os.environ.get("COMFY_DIR") or r"D:\ComfyUI")   # where ComfyUI is installed (set COMFY_DIR to change)

SEED_KEYS = {"seed", "noise_seed"}
TEXT_KEYS = {"prompt", "text", "positive", "negative", "string", "text_g", "text_l"}
NUM_KEYS = {"width", "height", "length", "steps", "cfg", "denoise", "batch_size", "frame_rate", "num_frames",
            "frames", "strength_model", "strength", "shift_video", "custom_width", "custom_height"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv", ".gif", ".avi"}


# ---------------------------------------------------------------- ComfyUI client
class Comfy:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def req(self, path, data=None, headers=None, timeout=60):
        r = urllib.request.Request(self.url + path, data=data, headers=headers or {})
        with urllib.request.urlopen(r, timeout=timeout) as f:
            return f.read()

    def json(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        return json.loads(self.req(path, data, {"Content-Type": "application/json"} if data else None))

    def upload(self, path):
        """Upload a picture or video into ComfyUI's input folder; returns the name to put in the graph."""
        b = uuid.uuid4().hex
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{path.name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + path.read_bytes() + \
               f"\r\n--{b}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{b}--\r\n".encode()
        res = json.loads(self.req("/upload/image", body, {"Content-Type": f"multipart/form-data; boundary={b}"}))
        return f"{res['subfolder']}/{res['name']}" if res.get("subfolder") else res["name"]

    def queue(self, graph, client_id):
        try:
            return self.json("/prompt", {"prompt": graph, "client_id": client_id})["prompt_id"]
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"ComfyUI rejected the workflow: {e.read().decode(errors='replace')[:1500]}")


def tell(e):
    """An error's text for the page, without this PC's folder in it (a file-not-found names the whole path)."""
    s = str(e)
    for root in (str(ROOT).replace("\\", "\\\\"), str(ROOT), ROOT.as_posix()):
        for sep in ("\\\\", "\\", "/", ""):
            s = s.replace(root + sep, "")
    return s


# ---------------------------------------------------------------- workflows
def find_workflow(name, paths=True):
    """paths: also take a path to any file (the command line). The web page passes False: a saved workflow's name
    only, or it could name any JSON file on this PC, another person's run included."""
    p = pathlib.Path(str(name))
    if paths and p.exists():
        return p
    if not paths and (not name or p.name != str(name) or p.name in (".", "..")):
        raise FileNotFoundError("No workflow of that name. Pick one from the list.")
    for d in WF_DIRS:
        for c in (d / name, d / f"{name}.json"):
            if c.exists():
                return c
    raise FileNotFoundError(f"No workflow called {name!r} in workflows/ or workflows/api/")


def load_graph(path):
    d = json.loads(pathlib.Path(path).read_text(encoding="utf8"))
    if isinstance(d, dict) and "prompt" in d and isinstance(d["prompt"], dict):
        d = d["prompt"]
    if "nodes" in d and "links" in d:
        raise ValueError(f"{pathlib.Path(path).name} is an editor (UI) workflow. Open it in ComfyUI and use "
                         "Workflow > Export (API), then save it into workflows/api/.")
    if not all(isinstance(v, dict) and "class_type" in v for v in d.values()):
        raise ValueError(f"{pathlib.Path(path).name} is not a ComfyUI API workflow")
    return d


def workflow_pictures():
    """The pictures the saved workflows start with, as ComfyUI names them: all /api/view may show."""
    out = set()
    for d in WF_DIRS:
        for f in d.glob("*.json") if d.exists() else []:
            try:
                out |= {str(x["value"]).replace("\\", "/") for x in fields(load_graph(f)) if x["kind"] == "image"}
            except Exception:
                pass
    return out


def list_workflows():
    seen, out = set(), []
    for d in WF_DIRS:
        for f in sorted(d.glob("*.json")) if d.exists() else []:
            if f.name in seen or f.name.endswith("_prompt.json"):
                continue
            try:
                g = load_graph(f)
                out.append({"name": f.stem, "file": str(f.relative_to(ROOT)), "ok": True, "nodes": len(g)})
                seen.add(f.name)
            except Exception as e:
                out.append({"name": f.stem, "file": str(f.relative_to(ROOT)), "ok": False, "why": str(e)})
    return out


def node_order(g):
    return sorted(g, key=lambda k: (0, int(k)) if k.isdigit() else (1, k))


def fields(g):
    """The inputs worth changing in a graph: pictures, videos, prompts, seeds, sizes and lengths."""
    out = []
    # H3 graphs wire each picture into "pictures.<Picture N>": name the loader after the slot it fills.
    slot = {}
    for n in g.values():
        for k, v in n.get("inputs", {}).items():
            m = re.search(r"<(Picture|Video) \d+>", k)
            if m and isinstance(v, list):
                slot.setdefault(str(v[0]), m.group(0))
    for nid in node_order(g):
        n = g[nid]
        cls, title = n["class_type"], n.get("_meta", {}).get("title") or n["class_type"]
        if nid in slot:
            title = slot[nid] if cls.startswith("LoadImage") else f"{slot[nid]} {title}"
        for k, v in n.get("inputs", {}).items():
            if isinstance(v, list):
                continue
            if cls.startswith("LoadImage") and k == "image":
                kind = "image"
            elif "LoadVideo" in cls and k in ("video", "file"):
                kind = "video"
            elif k in SEED_KEYS and isinstance(v, int):
                kind = "seed"
            elif isinstance(v, str) and (k in TEXT_KEYS or len(v) > 80):
                kind = "text"
            elif k == "filename_prefix":
                kind = "name"
            elif k in NUM_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool):
                kind = "number"
            else:
                continue
            out.append({"key": f"{nid}.{k}", "node": nid, "input": k, "title": title, "class": cls, "kind": kind,
                        "value": v})
    return out


def resolve(g, key):
    """Turn a --set KEY into the list of NODE.INPUT keys it means."""
    fs = fields(g)
    if "." in key and key.split(".", 1)[0] in g:
        return [key]
    if key in g:
        own = [f for f in fs if f["node"] == key]
        if len(own) == 1:
            return [own[0]["key"]]
        raise KeyError(f"Node {key} has {len(own)} fields ({', '.join(f['input'] for f in own) or 'none'}): "
                       f"use {key}.INPUT")
    by_kind = {"seed": "seed", "prompt": "text", "text": "text", "image": "image", "picture": "image", "video": "video"}
    if key.lower() in by_kind:
        hits = [f["key"] for f in fs if f["kind"] == by_kind[key.lower()]]
    else:
        hits = [f["key"] for f in fs if f["input"] == key or f["title"].lower() == key.lower()]
    if not hits:
        raise KeyError(f"Nothing called {key!r} in this workflow (see: python comfy_runner.py inspect WORKFLOW)")
    return hits


def page_values(wf_name, values, who):
    """What the web page may put into a saved workflow: plain values, and for a picture or video field either what
    the workflow already holds or a file this person uploaded. Returns (workflow path, values for start_run).
    Without this the page could name any file on this PC and have it read or rendered."""
    path = find_workflow(wf_name, paths=False)
    kinds = {f["key"]: f for f in fields(load_graph(path))}
    out = {}
    for key, val in (values or {}).items():
        f = kinds.get(key)
        if f is None:                                # only what the page shows; not any input of any node
            raise ValueError("That workflow has no such setting. Reload the page.")
        if f["kind"] in ("image", "video") and val != f["value"]:
            p = (ROOT / val).resolve() if isinstance(val, str) and val.startswith("uploads/") else None
            if p is None or UPLOADS.resolve() not in p.parents or not p.is_file() or not privacy.can_see(p, who):
                raise ValueError("That has to be a picture or video you uploaded. Choose it again.")
            val = str(p)
        out[key] = val
    return path, out


def apply_values(g, values, comfy, cache, at_files=True):
    """values: {NODE.INPUT: value}. Uploads local pictures/videos (once each) and fills the graph in place.
    at_files: a value "@path" stands for that file's text (the command line's --set prompt=@file.txt). Never for
    values that came from the web page."""
    kinds = {f["key"]: f for f in fields(g)}
    used = {}
    for key, val in values.items():
        nid, inp = key.split(".", 1)
        if nid not in g:
            raise KeyError(f"No node {nid}")
        f = kinds.get(key, {"kind": "raw", "value": g[nid]["inputs"].get(inp)})
        kind, old = f["kind"], f["value"]
        if at_files and isinstance(val, str) and val.startswith("@") and pathlib.Path(val[1:]).exists():
            val = pathlib.Path(val[1:]).read_text(encoding="utf-8-sig")   # -sig: drop a Windows BOM
        if kind in ("image", "video") and isinstance(val, str) and pathlib.Path(val).is_file():
            p = pathlib.Path(val).resolve()
            if kind == "video" and g[nid]["class_type"] == "VHS_LoadVideoPath":
                val = str(p).replace("\\", "/")          # this loader reads straight from disk
            else:
                if str(p) not in cache:
                    cache[str(p)] = comfy.upload(p)
                val = cache[str(p)]
        elif kind == "seed" or (isinstance(val, str) and val.lower() == "random" and isinstance(old, int)):
            val = random.randint(1, 2**31 - 1) if str(val).lower() == "random" else int(val)
        elif isinstance(old, bool):
            val = str(val).lower() in ("1", "true", "yes", "on")
        elif isinstance(old, int) and not isinstance(val, int):
            val = int(float(val))
        elif isinstance(old, float):
            val = float(val)
        g[nid]["inputs"][inp] = val
        used[key] = val
    return used


# ---------------------------------------------------------------- runs
_lock = threading.Lock()


def new_waiting_run(g, name, owner, **rec):
    """Save a run that waits in the shared queue (runs/<id>/graph_api.json); the dispatcher sends it to ComfyUI."""
    rid = f"{time.strftime('%Y%m%d-%H%M%S')}_{name}_{uuid.uuid4().hex[:6]}"
    (RUNS / rid).mkdir(parents=True, exist_ok=True)
    (RUNS / rid / "graph_api.json").write_text(json.dumps(g, indent=2), encoding="utf8")
    rec = {"id": rid, "workflow": name, "owner": owner, "prompt_id": "", "status": "waiting", "queued_at": time.time(),
           "outputs": [], "error": "", **rec}
    save_run(rec)
    return rec


def start_run(comfy, wf_name, values, count=1, cache=None, client_id="comfy_runner", owner=None):
    """Queue count runs of a workflow. Returns the run records (also saved under runs/).
    With owner (the web page), the runs wait in the shared queue instead of going straight to ComfyUI, and the
    values are taken as they are: no "@file" text, and wf_name is a path page_values() already checked."""
    path = find_workflow(wf_name)
    base = load_graph(path)
    seeds = [f["key"] for f in fields(base) if f["kind"] == "seed"]
    cache = {} if cache is None else cache
    runs = []
    for i in range(count):
        g = copy.deepcopy(base)
        vals = dict(values)
        if count > 1:
            for s in seeds:
                vals[s] = "random"
        used = apply_values(g, vals, comfy, cache, at_files=owner is None)
        if owner is not None:
            runs.append(new_waiting_run(g, path.stem, owner, values=used, raw_values=values))
            continue
        pid = comfy.queue(g, client_id)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        rid = f"{stamp}_{path.stem}_{pid[:6]}"
        d = RUNS / rid
        d.mkdir(parents=True, exist_ok=True)
        (d / "graph_api.json").write_text(json.dumps(g, indent=2), encoding="utf8")
        rec = {"id": rid, "workflow": path.stem, "prompt_id": pid, "values": used, "raw_values": values,
               "status": "queued", "queued_at": time.time(), "outputs": [], "error": ""}
        save_run(rec)
        runs.append(rec)
    return runs


def start_director_run(comfy, d, cache, owner=""):
    """d: the page's director form: name, refs [{path,kind,role}], sections, size, seconds, seed, takes.
    The takes wait in the shared queue."""
    import director
    refs = abs_refs(d.get("refs", []))
    prompt = director.compose(d.get("sections", {}))
    name = re.sub(r"[^\w-]+", "_", d.get("name") or "clip").strip("_")[:40] or "clip"
    takes = max(1, min(int(d.get("takes", 1)), 8))
    runs = []
    for i in range(takes):
        seed = d.get("seed") if takes == 1 else None
        g = director.build_graph(comfy, refs, prompt, d.get("size", "preview"), d.get("seconds", 5.9), seed,
                                 f"director/{name}", cache)
        s = g[director.N_NOISE]["inputs"]["noise_seed"]
        rec = new_waiting_run(g, name, owner, kind="director",
                              values={"seed": s, "size": d.get("size", "preview"), "seconds": d.get("seconds", 5.9)},
                              estimate_min=director.minutes_for(d.get("size", "preview"), d.get("seconds", 5.9),
                                                                any(r["kind"] == "video" for r in refs)),
                              director={**d, "seed": s, "takes": 1}, monitor=bool(d.get("monitor", True)))
        (RUNS / rec["id"] / "prompt.txt").write_text(prompt, encoding="utf8")
        runs.append(rec)
    return runs


def still_source(d):
    """(prompt, pictures) for a still: the Qwen prompt and the pictures it wires in, in <imageN> order.
    d["from"]: 'clip' (a film clip's first frame: d has refs, shared, clips, clip = its index) or 'shot' (the one-shot
    prompt's first frame: refs, sections) use one picture per character; else d["prompt"], written by hand or by
    Write prompt, where the page's <Picture N> tags name the references: only those are sent (none named: all)."""
    import director
    refs = abs_refs(d.get("refs", []))
    if d.get("from") == "clip":
        sub, secs = director.clip_view(refs, d.get("shared", {}), d["clips"][int(d["clip"])])
        return director.still_from_clip(secs, sub), director.still_pictures(sub, True)
    if d.get("from") == "shot":
        return director.still_from_clip(d.get("sections", {}), refs), director.still_pictures(refs, True)
    only = director.named_pictures(d.get("prompt", ""))
    prompt = director.still_prompt(d.get("prompt", ""), refs, d.get("subjects", ""), only=only)
    if not prompt:
        raise ValueError("Write what the picture shows first")
    return prompt, director.still_pictures(refs, only=only)


def start_still(comfy, d, cache, owner=""):
    """Qwen-Image 2.1 stills (one per count), each waiting in the shared queue like a take."""
    import director
    prompt, pics = still_source(d)                        # pics: exactly what the graph wires in, in <imageN> order
    name = re.sub(r"[^\w-]+", "_", d.get("name") or "still").strip("_")[:40] or "still"
    count = max(1, min(int(d.get("count", 1)), 8))
    fast, shape = d.get("fast", True) is not False, d.get("shape", "wide")
    runs = []
    for i in range(count):
        seed = d.get("seed") if count == 1 else None
        g = director.build_still_graph(comfy, pics, prompt, shape, fast, seed, f"director/{name}_still", cache)
        s = g["8"]["inputs"]["seed"]
        rec = new_waiting_run(g, f"{name}_still", owner, kind="still",
                              values={"seed": s, "size": shape, "fast": fast},
                              estimate_min=0.4 if fast else 0.8,
                              # as made: the pictures in <imageN> order and the prompt that names them, so Another one
                              # and Use these settings repeat it exactly (a clip's still has only that clip's pictures)
                              still={"name": d.get("name", ""), "shape": shape, "fast": fast, "prompt": prompt, "seed": s,
                                     "from": d.get("from") or "prompt",
                                     "refs": [{"path": rel_path(r["path"]), "kind": "image", "role": r.get("role", ""),
                                               "labels": r.get("labels", ""), "looks": r.get("looks", ""),
                                               "name": r.get("name", "")}
                                              for r in pics[:director.STILL_MAX]]})
        (RUNS / rec["id"] / "prompt.txt").write_text(prompt, encoding="utf8")
        runs.append(rec)
    return runs


def start_film(comfy, d, cache, owner=""):
    """d: name, refs, shared {subjects, music}, clips [{title, seconds, sections}], size, seed, idea.
    Puts every clip in the shared queue as its own run, plus a film record that joins them when they are all done."""
    import director
    refs = abs_refs(d.get("refs", []))
    clips = d.get("clips") or []
    if not clips:
        raise ValueError("Plan the scenes first")
    name = re.sub(r"[^\w-]+", "_", d.get("name") or "film").strip("_")[:40] or "film"
    size = d.get("size", "preview")
    seed = d.get("seed")
    seed = int(seed) if str(seed).strip().isdigit() else random.randint(1, 2**31 - 1)   # one seed: steadier look
    fid = f"{time.strftime('%Y%m%d-%H%M%S')}_{name}_film"
    (RUNS / fid).mkdir(parents=True, exist_ok=True)
    chain = bool(d.get("chain", True))             # one Geiru chain: each clip continues from the one before
    parts, est = [], 0
    t0 = time.time()
    for i, c in enumerate(clips):
        rec = film_clip_run(comfy, d, refs, i, seed, size, name, fid, owner, cache, chain_folder(fid) if chain else None,
                            parts[-1] if parts else None)
        est += rec["estimate_min"]
        rec["queued_at"] = t0 + i * 0.001                           # keep clip order
        save_run(rec)
        parts.append(rec["id"])
    rec = {"id": fid, "workflow": name, "kind": "film", "owner": owner, "parts": parts, "status": "queued", "queued_at": time.time(),
           "outputs": [], "error": "", "values": {"seed": seed, "size": size, "clips": len(parts)},
           "estimate_min": round(est, 1), "chain": chain_folder(fid) if chain else None,
           "director": {**d, "seed": seed, "chain": chain}, "monitor": bool(d.get("monitor", True))}
    save_run(rec)
    return rec


def chain_folder(fid):
    """Where a film version's chain keeps its latents, relative to ComfyUI's output folder."""
    import director
    return f"{director.CHAIN_ROOT}/{fid}"


def film_clip_run(comfy, d, refs, i, seed, size, name, fid, owner, cache, folder=None, after=None):
    """The waiting run for clip i (0-based) of film d. folder: the film's chain folder (None: a separate clip).
    after: the run of the clip before it in the chain, which must finish first."""
    import director
    c = d["clips"][i]
    sub, secs = director.clip_view(refs, d.get("shared", {}), c)      # only this clip's references, renumbered
    prompt = director.compose(secs)
    secs_n = c.get("seconds", 8)
    if folder:
        shot = i + 1
        g = director.build_chain_graph(comfy, sub, prompt, size, secs_n, seed, f"director/{name}_clip{shot:02d}", cache,
                                       shot, folder, director.chain_scenes(d["clips"])[shot])
        frames = director.chain_length(secs_n)
    else:
        g = director.build_graph(comfy, sub, prompt, size, secs_n, seed, f"director/{name}_clip{i + 1:02d}", cache)
        frames = director.snap_length(secs_n)
    clip_soundtrack(comfy, d, g, i, fid, bool(folder))
    rec = new_waiting_run(g, f"{name}_clip{i + 1:02d}", owner, kind="director", film=fid, clip=i + 1,
                          values={"seed": seed, "size": size, "seconds": secs_n, "frames": frames},
                          estimate_min=director.minutes_for(size, frames / director.FPS,
                                                            any(r["kind"] == "video" for r in sub)))
    if folder:
        rec["chain"] = {"folder": folder, "shot": i + 1, "after": after}
    rec["workflow"] = f"{name} · {c.get('title') or f'clip {i + 1}'}"
    save_run(rec)
    (RUNS / rec["id"] / "prompt.txt").write_text(prompt, encoding="utf8")
    return rec


def soundtrack_of(d):
    """The film's soundtrack file on disk, or None when it has none."""
    p = (d.get("soundtrack") or {}).get("path")
    if not p:
        return None
    p = live_path(ROOT / p if not pathlib.Path(p).is_absolute() else p)
    if not p.is_file():
        raise ValueError("The film's soundtrack file is missing. Choose it again.")
    return p


def clip_soundtrack(comfy, d, g, i, fid, chain):
    """When film d has a soundtrack: cut clip i's piece (0-based) and lock it into the clip's graph g."""
    import director
    track = soundtrack_of(d)
    if not track:
        return
    frames = director.film_frames(d["clips"], chain)
    piece = RUNS / fid / f"{fid}_sound{i + 1:02d}.flac"
    cut_soundtrack(track, director.soundtrack_start(frames, i, chain), frames[i] / director.FPS, piece)
    director.add_soundtrack(g, comfy.upload(piece), frames[i])


def cut_soundtrack(src, start, seconds, dst):
    """Seconds start..start+seconds of src as a stereo FLAC of exactly that length (silence past the end of src)."""
    import subprocess
    pathlib.Path(dst).parent.mkdir(parents=True, exist_ok=True)
    part = (f"[1:a]atrim=start={start:.4f}:end={start + seconds:.4f},asetpts=PTS-STARTPTS,aresample=44100,"
            "aformat=sample_fmts=fltp:channel_layouts=stereo[a];[0:a][a]amix=inputs=2:duration=first:normalize=0[o]")
    p = subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-t", f"{seconds:.4f}", "-i",
                        "anullsrc=r=44100:cl=stereo", "-i", str(src), "-filter_complex", part, "-map", "[o]",
                        "-t", f"{seconds:.4f}", "-c:a", "flac", str(dst)], capture_output=True, text=True,
                       encoding="utf8", errors="replace")
    if p.returncode:
        raise RuntimeError(f"Cutting the soundtrack failed: {p.stderr[-300:]}")
    return dst


def lay_soundtrack(film, src):
    """Give the joined film the original soundtrack (the clips' own sound went through H3's audio coder and back).
    The film's length stays; a short soundtrack ends in silence."""
    import subprocess
    tmp = pathlib.Path(film).with_suffix(".sound.mp4")
    p = subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", str(film), "-i", str(src), "-map", "0:v", "-map", "1:a",
                        "-c:v", "copy", "-af", "apad", "-c:a", "aac", "-b:a", "192k", "-shortest",
                        "-movflags", "+faststart", str(tmp)], capture_output=True, text=True, encoding="utf8", errors="replace")
    if p.returncode:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(p.stderr[-300:])
    tmp.replace(film)


def copy_chain_latents(old_folder, new_folder, upto):
    """A new version of a chained film reuses clips 1..upto: copy their saved latents so the next clip can continue."""
    src, dst = COMFY_DIR / "output" / old_folder, COMFY_DIR / "output" / new_folder
    dst.mkdir(parents=True, exist_ok=True)
    for k in range(1, upto + 1):
        f = src / f"clip_{k:05d}.safetensors"
        if not f.is_file():
            raise RuntimeError(f"Clip {k}'s saved latent is missing ({f}), so the chain can't continue from it. "
                               "Redo the film from that clip.")
        shutil.copyfile(f, dst / f.name)


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def chain_cuts(frames):
    """For a chained film: (frames cut off the start, frames kept) of each clip, so the overlaps play once.
    frames: each clip's frame count. Clip k+1's first 22 frames repeat clip k's frames up to its last 17."""
    import director
    n, out = len(frames), []
    for i, f in enumerate(frames):
        head = director.CHAIN_CUT_HEAD if i > 0 else 0
        tail = director.CHAIN_CUT_TAIL if i < n - 1 else 0
        out.append((head, max(1, int(f) - head - tail)))
    return out


def stitch(files, dst, size, cuts=None):
    """Join clips in order (same size, 24 fps), keeping their sound. cuts: [(start frame, frames kept)] per clip,
    for a chained film whose clips overlap. Each clip is scaled to fit and padded, never stretched."""
    import subprocess
    w, h = (640, 352) if size == "preview" else (864, 480)
    n = len(files)
    ins = sum([["-i", str(f)] for f in files], [])
    vt = [f"trim=start_frame={c[0]}:end_frame={c[0] + c[1]},setpts=PTS-STARTPTS," if cuts else "" for c in (cuts or [0] * n)]
    at = [f"atrim=start={c[0] / 24}:end={(c[0] + c[1]) / 24},asetpts=PTS-STARTPTS," if cuts else "" for c in (cuts or [0] * n)]
    v = "".join(f"[{i}:v]fps=24,{vt[i]}scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}];" for i in range(n))
    a = "".join(f"[{i}:a]{at[i]}aresample=48000,aformat=channel_layouts=stereo[a{i}];" for i in range(n))
    cat = "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    p = subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *ins, "-filter_complex", v + a + cat, "-map", "[v]",
                        "-map", "[a]", "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-c:a", "aac",
                        "-b:a", "192k", "-movflags", "+faststart", str(dst)], capture_output=True, text=True,
                       encoding="utf8", errors="replace")
    if p.returncode:                                   # a clip without sound: join the pictures only
        vcat = "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]"
        p = subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *ins, "-filter_complex", v + vcat, "-map", "[v]",
                            "-c:v", "libx264", "-crf", "18", "-movflags", "+faststart", str(dst)],
                           capture_output=True, text=True, encoding="utf8", errors="replace")
        if p.returncode:
            raise RuntimeError(p.stderr[-400:])


def read_run(rid):
    return json.loads((RUNS / pathlib.Path(rid).name / "run.json").read_text(encoding="utf8"))


def best_video(rec):
    vids = [o for o in rec.get("outputs", []) if o.lower().endswith((".mp4", ".webm", ".mov"))]
    vids.sort(key=lambda o: ("audio" not in o, o))                  # the version with sound first
    return RUNS / rec["id"] / vids[0] if vids else None


def source_of(rid, clip=None):
    """What a take or a film clip was made from: sections (all six), refs, seconds, seed, size, its video."""
    import director
    rec = read_run(rid)
    if rec.get("film") and clip is None:                               # a film's clip run: go through its film
        rid, clip, rec = rec["film"], rec["clip"], read_run(rec["film"])
    if rec.get("kind") == "film":
        d = rec["director"]
        if clip is None:
            raise ValueError("Pick one clip of the film")
        c = d["clips"][int(clip) - 1]
        part = read_run(rec["parts"][int(clip) - 1])
        sub, secs = director.clip_view(d.get("refs", []), d.get("shared", {}), c)   # as this clip was rendered
        return {"title": f"{rec['workflow']} · clip {clip}: {c.get('title', '')}", "film": rec["id"], "clip": int(clip),
                "sections": secs, "refs": [{k: v for k, v in r.items() if k not in ("tag", "film_tag")} for r in sub],
                "seconds": c.get("seconds", 8), "seed": d.get("seed"), "size": d.get("size", "preview"),
                "video": best_video(part), "run": part, "style": styles.of(d)}
    d = rec.get("director")
    if not d:
        raise ValueError("Only Director takes and films can be fixed here")
    return {"title": rec["workflow"], "film": None, "clip": None, "sections": d.get("sections", {}),
            "refs": d.get("refs", []), "seconds": d.get("seconds", 5.9), "seed": rec["values"].get("seed"),
            "size": d.get("size", "preview"), "video": best_video(rec), "run": rec, "style": styles.of(d)}


def rel_path(p):
    """A path inside the app as the page writes it (uploads/x.jpg); others stay absolute."""
    try:
        return str(pathlib.Path(p).resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(p)


LOG = ROOT / "logs" / "director.log"
_log_lock = threading.Lock()


def note(msg):
    """One dated line in logs/director.log: uploads, refused requests, crashes. Kept to about 2 MB, plus one older file."""
    try:
        with _log_lock:
            LOG.parent.mkdir(exist_ok=True)
            if LOG.exists() and LOG.stat().st_size > 2_000_000:
                os.replace(LOG, LOG.with_suffix(".old.log"))
            with LOG.open("a", encoding="utf8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except OSError:
        pass


class QuietServer(ThreadingHTTPServer):
    """A phone that leaves a page or scrubs a video drops its connection: not an error worth forty lines each.
    Anything else goes to the log file and the console."""
    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if isinstance(e, (ConnectionError, TimeoutError)):
            return
        import traceback
        note(f"CRASH  from {client_address[0]}\n{traceback.format_exc()}")
        super().handle_error(request, client_address)


def same_upload(body):
    """An upload with exactly these bytes, or None. Re-adding a picture then keeps its path, so the asset library's
    role, labels and details seen for it come back instead of starting blank."""
    import hashlib
    want = hashlib.sha256(body).digest()
    for f in UPLOADS.glob("*") if UPLOADS.exists() else []:
        try:
            if f.is_file() and f.stat().st_size == len(body) and hashlib.sha256(f.read_bytes()).digest() == want:
                return f
        except OSError:
            continue
    return None


def keep_upload(body, name, who):
    """Put a file in uploads/ as this person's: (where it is, whether it was already there). The same bytes again
    reuse the file, unless it is someone else's: then this person gets their own copy."""
    import director
    if not director.kind_of(name):                   # anything else (a web page, a script) is never kept or served
        raise ValueError("Only pictures, videos and sounds can be uploaded here.")
    dst = same_upload(body)
    if dst is not None and not privacy.can_see(dst, who):
        dst = None
    again = dst is not None
    if dst is None:
        UPLOADS.mkdir(parents=True, exist_ok=True)
        dst = UPLOADS / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
        dst.write_bytes(body)
    if director.kind_of(dst) and refstudio.assets.key(dst) not in refstudio.assets.load():
        # whose it is, from the start: other people never see it, and all of this person's devices do
        refstudio.assets.update(dst, owner=who, kind=director.kind_of(dst))
    return dst, again


EXAMPLES = ROOT / "examples"


def load_example(name, who):
    """A packaged example (examples/<name>/plan.json and its pictures) as a draft for this person: the pictures
    become their uploads, and the plan's file names become those paths. The first render is then one click away."""
    folder = EXAMPLES / pathlib.Path(name or "pancake_morning").name
    if not (folder / "plan.json").is_file():
        raise ValueError("This copy has no example to load")
    plan = json.loads((folder / "plan.json").read_text(encoding="utf8"))
    draft, at = plan["draft"], {}
    for r in draft["refs"]:
        file = pathlib.Path(r["path"]).name
        at[r["path"]] = rel_path(keep_upload((folder / file).read_bytes(), file, who)[0])
        r["path"] = at[r["path"]]
    for clip in (draft.get("film") or {}).get("clips") or []:
        clip["refs"] = [at.get(p, p) for p in clip.get("refs") or []]
    return {"title": plan.get("title", ""), "draft": draft}


def abs_refs(refs):
    return [{**r, "path": str(live_path(ROOT / r["path"] if not pathlib.Path(r["path"]).is_absolute() else r["path"]))}
            for r in refs]


def grab_frame(video, out, at=None, from_end=False):
    """One still from a video (at seconds, or the very last frame)."""
    import subprocess
    pos = ["-sseof", "-0.1"] if from_end else ["-ss", str(at or 0)]
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *pos, "-i", str(video), "-frames:v", "1", "-update", "1", str(out)],
                   capture_output=True, timeout=60)
    return pathlib.Path(out) if pathlib.Path(out).is_file() else None


def result_frames(src):
    """Four stills of a result for the language model to look at: start, middle, three quarters, end."""
    v = src["video"]
    if not v:
        return []
    d = RUNS / src["run"]["id"] / "frames"
    d.mkdir(exist_ok=True)
    secs = float(src["seconds"] or 6)
    out = []
    for label, at in (("the start", 0.2), ("the middle", secs * 0.5), ("three quarters", secs * 0.75)):
        f = grab_frame(v, d / f"at_{at:.1f}s.png", at)
        if f:
            out.append((f"{label} ({at:.1f} s)", str(f)))
    f = grab_frame(v, d / "last_frame.png", from_end=True)
    if f:
        out.append(("the end", str(f)))
    return out


def make_package(rid):
    """A .zip with everything needed to remake or fix a take or a film elsewhere: the video(s), the prompt as written
    for H3 and in plain words for other tools, the reference files, first and last frames, and the settings."""
    import director, zipfile
    rec = read_run(rid)
    safe = lambda s: re.sub(r"[^\w .'-]+", "_", s).strip()[:60] or "clip"
    name = safe(rec["workflow"].replace("_", " "))
    dst = RUNS / rec["id"] / f"{name} package.zip"
    tmp = RUNS / rec["id"] / "frames"
    tmp.mkdir(exist_ok=True)

    def clip_files(z, folder, src):
        if src["video"]:
            z.write(src["video"], f"{folder}{src['video'].name}")
            for nm, kw in (("first_frame.png", {"at": 0}), ("last_frame.png", {"from_end": True})):
                f = grab_frame(src["video"], tmp / f"{src['run']['id'][-6:]}_{nm}", **kw)
                if f:
                    z.write(f, folder + nm)
        z.writestr(folder + "prompt_for_H3.txt", director.compose(src["sections"]))
        z.writestr(folder + "prompt_plain.txt", director.plain_prompt(src["sections"], abs_refs(src["refs"]), src["seconds"]))
        z.writestr(folder + "settings.json", json.dumps({"seconds": src["seconds"], "seed": src["seed"], "size": src["size"],
                                                         "frames": director.snap_length(src["seconds"]), "fps": director.FPS},
                                                        indent=1))
        if src.get("film"):                       # a film clip's own references, numbered as its prompts name them
            for r in director.tag_refs(abs_refs(src["refs"])):
                if pathlib.Path(r["path"]).is_file():
                    z.write(r["path"], folder + "references/" + director.ref_file_name(r))

    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        if rec.get("kind") == "film":
            d = rec["director"]
            for o in rec.get("outputs", []):
                z.write(RUNS / rec["id"] / o, o)
            for i in range(len(d["clips"])):
                t = re.sub(r"^\d+\s*[·.:-]\s*", "", d["clips"][i].get("title", ""))
                clip_files(z, f"clips/{i + 1:02d} {safe(t)}/", source_of(rec["id"], i + 1))
            refs = d.get("refs", [])
        else:
            src = source_of(rec["id"])
            clip_files(z, "", src)
            refs = src["refs"]
        for r in director.tag_refs(abs_refs(refs), limit=False):     # a film: its whole library, numbered film-wide
            if pathlib.Path(r["path"]).is_file():
                z.write(r["path"], "references/" + director.ref_file_name(r))
        z.writestr("README.txt", "prompt_plain.txt works in any video tool: paste it, and give the tool the files in\n"
                   "references/ (or first_frame.png / last_frame.png as a start image for continuity).\n"
                   "In a film, each clip's folder has its own references/, numbered as that clip's prompts name them.\n"
                   "prompt_for_H3.txt is the exact prompt this app sent to MiniMax H3; settings.json has its seed and length.\n")
    return dst


def redo_film_clip(comfy, film_id, clip_no, sections, cache, owner="", new_seed=False):
    """A new version of a film with one clip re-rendered from new sections; the other clips are reused as they are."""
    return redo_film_clips(comfy, film_id, {int(clip_no): sections}, cache, owner, new_seed)


def newest_version(film_id, runs=None):
    """The newest live version of a film (following based_on forward), so a fix builds on every fix before it."""
    runs = runs if runs is not None else load_runs(400)
    cur = film_id
    while True:
        kids = [r["id"] for r in runs if r.get("kind") == "film" and r.get("based_on") == cur
                and r.get("status") not in ("error", "cancelled")]
        if not kids:
            return cur
        cur = max(kids)


TRASH = "_trash"                                   # runs/_trash/<id>: deleted runs, kept until emptied by hand


def delete_run(rid):
    """Move a take, still or film out of the list into runs/_trash (nothing is erased). A film takes its clips with it,
    except clips another version still uses, and its chain latents. The versions before and after it stay linked."""
    import iterate
    rid = pathlib.Path(rid).name
    rec = read_run(rid)
    if rec.get("film"):
        raise ValueError("This is a clip of a film: delete the film instead")
    if rec.get("status") in ("waiting", "queued", "running", "stitching"):
        raise ValueError("It is still in the queue or rendering: cancel it first")
    with _q_lock:                                        # not while the dispatcher starts a job or a check on it
        busy = [j for j in JOBS.values() if j["status"] in ("waiting", "running")
                and (j.get("payload") or {}).get("id") in (rid, *rec.get("parts", []))]
        if busy:                                         # (the jobs, not the run's saved state: a restart drops jobs)
            raise ValueError("It is being checked or fixed: wait for that to finish, or cancel it in the queue")
        runs = load_runs(100000)
        if iterate.running_on(rid, runs):
            raise ValueError("It is iterating: stop the iteration first")
        others = [r for r in runs if r["id"] != rid]
        used = {p for r in others if r.get("kind") == "film" for p in r.get("parts", [])}
        gone = [rid] + [p for p in rec.get("parts", []) if p not in used and (RUNS / p).is_dir()]
        trash = RUNS / TRASH / rid
        if trash.exists():                               # deleted before and put back by hand
            trash = RUNS / TRASH / f"{rid}_{time.strftime('%Y%m%d-%H%M%S')}"
        trash.mkdir(parents=True)
        moved = []
        try:
            for p in gone:                               # each folder as it was: moving it back restores it
                os.rename(RUNS / p, trash / p)           # same drive: all of a folder moves, or none of it
                moved.append(p)
        except OSError as e:                             # a file is open (a video playing, a check reading it)
            for p in moved:
                os.rename(trash / p, RUNS / p)
            shutil.rmtree(trash, ignore_errors=True)
            raise ValueError("A file of it is open (is its video playing?): close it and delete again") from e
        # the chain latents stay on ComfyUI's drive, renamed aside: no copying of gigabytes while the page waits
        chain = rec.get("chain") if isinstance(rec.get("chain"), str) else None
        chain_at = None
        if chain and (COMFY_DIR / "output" / chain).is_dir():
            src = COMFY_DIR / "output" / chain
            dst = src.parent / TRASH / trash.name
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.rename(src, dst)
                chain_at = str(dst)
            except OSError:
                pass                                     # left where they were; nothing else reads them
        for r in others:                                 # whatever built on this now builds on the one before it
            for key, before in (("based_on", rec.get("based_on")), ("fixes", rec.get("fixes") or rec.get("based_on"))):
                if r.get(key) == rid:
                    try:
                        cur = read_run(r["id"])          # as it is now, not as it was when the list was read
                    except (OSError, ValueError):
                        continue
                    cur[key] = before
                    save_run(cur)
        (trash / "deleted.json").write_text(json.dumps({"id": rid, "at": time.time(), "moved": gone, "chain": chain,
                                                        "chain_at": chain_at, "based_on": rec.get("based_on")},
                                                       indent=1), encoding="utf8")
    return {"deleted": rid, "clips_moved": len(gone) - 1, "clips_kept": [p for p in rec.get("parts", []) if p in used],
            "gone": gone}


def live_path(p):
    """A file as it is on disk now. A picture inside a run that was deleted since (a still used as a reference) is
    found in the trash, so drafts and renders that use it keep working until the trash is emptied."""
    p = pathlib.Path(p)
    if p.exists():
        return p
    try:
        rel = p.resolve().relative_to(RUNS.resolve())
    except (ValueError, OSError):
        return p
    if len(rel.parts) < 2 or rel.parts[0] == TRASH:
        return p
    found = sorted((RUNS / TRASH).glob(f"*/{rel.parts[0]}/{'/'.join(rel.parts[1:])}"))
    return found[-1] if found else p


def redo_film_clips(comfy, film_id, fixes, cache, owner="", new_seed=False, recheck=None, iteration=None):
    """A new version of a film with some clips re-rendered from new sections ({clip_no: sections}); the other clips are
    reused as they are. recheck: {clip_no: [findings]} for the fidelity monitor to re-check on the new clips.
    new_seed: True for every redone clip, or a set of clip numbers. iteration: the run whose Iterate made this."""
    import director
    film = read_run(film_id)
    d = copy.deepcopy(film["director"])
    version = int(d.get("version", 1)) + 1
    base = re.sub(r"[^\w-]+", "_", d.get("name") or "film").strip("_")[:40] or "film"
    fid = f"{time.strftime('%Y%m%d-%H%M%S')}_{base}_v{version}_film"
    (RUNS / fid).mkdir(parents=True, exist_ok=True)
    parts, est = list(film["parts"]), 0
    if film.get("chain"):
        # a chain: every clip after the first one redone continues from it, so those are made again too
        return _redo_chain(comfy, film, d, version, base, fid, fixes, cache, owner, new_seed, recheck, iteration)
    for clip_no in sorted(int(k) for k in fixes):
        reseed = new_seed is True or (isinstance(new_seed, (set, list, tuple)) and clip_no in new_seed)
        seed = random.randint(1, 2**31 - 1) if reseed else d.get("seed")
        sections, i = fixes[clip_no] if clip_no in fixes else fixes[str(clip_no)], clip_no - 1
        # fixes come in the clip's own reference numbers (see source_of); the film keeps library-wide ones
        _, seen = director.clip_view(d.get("refs", []), d["shared"], d["clips"][i])
        lib_secs = director.unclip(sections, d.get("refs", []), d["shared"], d["clips"][i])
        d["clips"][i]["sections"] = {**d["clips"][i]["sections"],
                                     **{k: v for k, v in lib_secs.items() if k in ("summary", "keep", "shot", "sound")}}
        for k in ("subjects", "music"):
            if k in sections and sections[k] != seen.get(k):          # changed: unchanged text may hide unused tags
                d["shared"][k] = lib_secs[k]
        c = d["clips"][i]
        sub, secs = director.clip_view(abs_refs(d.get("refs", [])), d["shared"], c)
        prompt = director.compose(secs)
        g = director.build_graph(comfy, sub, prompt, d.get("size", "preview"), c.get("seconds", 8),
                                 seed, f"director/{base}_v{version}_clip{i + 1:02d}", cache)
        clip_soundtrack(comfy, d, g, i, fid, False)
        rec = new_waiting_run(g, f"{base}_v{version}_clip{i + 1:02d}", owner, kind="director", film=fid, clip=i + 1,
                              values={"seed": seed, "size": d.get("size", "preview"), "seconds": c.get("seconds", 8)},
                              estimate_min=director.minutes_for(d.get("size", "preview"), c.get("seconds", 8),
                                                                any(r["kind"] == "video" for r in sub)))
        rec["workflow"] = f"{base} v{version} · {c.get('title') or f'clip {i + 1}'}"
        save_run(rec)
        (RUNS / rec["id"] / "prompt.txt").write_text(prompt, encoding="utf8")
        parts[i] = rec["id"]
        est += rec["estimate_min"]
    d["version"] = version
    redone = sorted(int(k) for k in fixes)
    frec = {"id": fid, "workflow": f"{base} v{version}", "kind": "film", "owner": owner, "parts": parts, "status": "queued",
            "queued_at": time.time(), "outputs": [], "error": "", "based_on": film_id, "redone_clips": redone,
            "redone_clip": redone[0] if len(redone) == 1 else None, "monitor": bool(film.get("monitor", True) or recheck or iteration),
            "values": {**film["values"], "clips": len(parts)}, "estimate_min": round(est, 1), "director": d}
    if recheck:
        frec["recheck"] = {str(k): v for k, v in recheck.items()}
        frec["fixes"] = film_id                     # the fix round's version: one per film
    if iteration:
        frec["iteration"] = iteration
    save_run(frec)
    return frec


def _apply_fix(d, clip_no, sections):
    """Write a fix (in the clip's own reference numbers) into film d's clip and shared sections."""
    import director
    i = clip_no - 1
    _, seen = director.clip_view(d.get("refs", []), d["shared"], d["clips"][i])
    lib_secs = director.unclip(sections, d.get("refs", []), d["shared"], d["clips"][i])
    d["clips"][i]["sections"] = {**d["clips"][i]["sections"],
                                 **{k: v for k, v in lib_secs.items() if k in ("summary", "keep", "shot", "sound")}}
    for k in ("subjects", "music"):
        if k in sections and sections[k] != seen.get(k):              # changed: unchanged text may hide unused tags
            d["shared"][k] = lib_secs[k]


def _redo_chain(comfy, film, d, version, base, fid, fixes, cache, owner, new_seed, recheck, iteration):
    """redo_film_clips for a chained film: clips before the first fix are reused (their latents copied into this
    version's chain folder); that clip and every one after it are made again, in order."""
    fixes = {int(k): v for k, v in fixes.items()}
    first = min(fixes)
    for k in sorted(fixes):
        _apply_fix(d, k, fixes[k])
    folder = chain_folder(fid)
    copy_chain_latents(film["chain"], folder, first - 1)
    parts, est, t0 = list(film["parts"])[:len(d["clips"])], 0, time.time()
    refs = abs_refs(d.get("refs", []))
    for k in range(first, len(d["clips"]) + 1):
        reseed = k in fixes and (new_seed is True or (isinstance(new_seed, (set, list, tuple)) and k in new_seed))
        seed = random.randint(1, 2**31 - 1) if reseed else d.get("seed")
        rec = film_clip_run(comfy, d, refs, k - 1, seed, d.get("size", "preview"), f"{base}_v{version}", fid, owner,
                            cache, folder, parts[k - 2] if k > 1 else None)
        rec["workflow"] = f"{base} v{version} · {d['clips'][k - 1].get('title') or f'clip {k}'}"
        rec["queued_at"] = t0 + k * 0.001
        save_run(rec)
        parts[k - 1] = rec["id"]
        est += rec["estimate_min"]
    d["version"] = version
    redone = sorted(fixes)
    frec = {"id": fid, "workflow": f"{base} v{version}", "kind": "film", "owner": owner, "parts": parts, "status": "queued",
            "queued_at": time.time(), "outputs": [], "error": "", "based_on": film["id"], "redone_clips": redone,
            "redone_clip": redone[0] if len(redone) == 1 else None, "remade_after": list(range(first + 1, len(parts) + 1)),
            "monitor": bool(film.get("monitor", True) or recheck or iteration), "chain": folder,
            "values": {**film["values"], "clips": len(parts)}, "estimate_min": round(est, 1), "director": d}
    if recheck:
        frec["recheck"] = {str(k): v for k, v in recheck.items()}
        frec["fixes"] = film["id"]
    if iteration:
        frec["iteration"] = iteration
    save_run(frec)
    return frec


# ---------------------------------------------------------------- the fidelity monitor's jobs (see fidelity.py)
_CACHE = {}                      # uploads to ComfyUI, for jobs that build graphs outside a web request
OPEN_FINDING = ("open", "agreed", "wrong")


def fixable(c):
    """A finding the fix round takes on: open, and not an app problem (a new prompt can't fix those)."""
    return c.get("status") in OPEN_FINDING and c.get("fix") != "pipeline"


def fix_takes(c, pf, join=False):
    """Does the fix round take this finding on? A clip gets one automatic round; after it (round 2) only what the
    owner decided themself: a finding they agreed with or called wrong, or a note of theirs. A continuity finding
    (join) is found anew in every version, so it has had no round yet. The page offers the button by the same rule."""
    return fixable(c) and (join or pf.get("round") != 2 or c.get("kind") == "human" or c.get("status") in ("agreed", "wrong"))


def film_fidelity(rec):
    """A film's fidelity from its clips' reviews and rules, its continuity checks and its own rules (the join): verdict
    per clip and overall."""
    import fidelity
    f = rec.get("fidelity") or {}
    cont = f.get("continuity") or {}
    clips = {}
    for k, pid in enumerate(rec["parts"], 1):
        try:
            part = read_run(pid)
        except Exception:
            continue
        pf = part.get("fidelity")
        if pf and "checks" in pf:
            pf = fidelity.finish({**pf, "continuity": cont.get(str(k), [])})
            clips[str(k)] = pf["verdict"]
    done = len(clips) == len(rec["parts"])
    whole = fidelity.finish({"checks": [], "rules": f.get("film_rules", [])})["verdict"]
    verdicts = list(clips.values()) + [whole]
    verdict = ("flawed" if "flawed" in verdicts else "unsure" if "unsure" in verdicts else "pass") if done else None
    return {"verdict": verdict, "clips": clips}


def fidelity_items(rec):
    """Every check of a take or film (model checks, owner checks, rules, continuity, the film's own rules)."""
    f = rec.get("fidelity") or {}
    if rec.get("kind") == "film":
        parts = []
        for p in rec["parts"]:
            try:
                parts.append(read_run(p).get("fidelity") or {})
            except Exception:
                parts.append({})
        return ([c for pf in parts for c in pf.get("checks", []) + pf.get("owner", []) + pf.get("rules", [])]
                + [c for lst in (f.get("continuity") or {}).values() for c in lst] + f.get("film_rules", []))
    return f.get("checks", []) + f.get("owner", []) + f.get("rules", [])


def add_note(rid, clip, text, who="", liked=False):
    """The owner's note on a take, or on one clip of a film, added to that clip's checks. A problem is a finding they
    agree with: the fix round and Iterate write it into the clip's fixed prompt, and the re-check asks whether it is
    gone. Something they liked is kept in every rewrite of that clip, and the re-check asks whether it still is."""
    import fidelity
    text = str(text or "").strip()
    if not text:
        raise ValueError("Write what is wrong first")
    rec = read_run(rid)
    if rec.get("kind") == "film":
        if not 1 <= int(clip or 0) <= len(rec["parts"]):
            raise ValueError("Pick which clip")
        target = read_run(rec["parts"][int(clip) - 1])
    else:
        target = rec
    f = target.get("fidelity") or {}
    item = fidelity.human_item(text, who, f.get("checks", []), liked=liked)
    f["checks"] = f.get("checks", []) + [item]
    target["fidelity"] = {**fidelity.finish(f), "status": f.get("status", "done")}
    save_run(target)
    rec = read_run(rid)
    if not liked:
        rec.pop("approved", None)
    if rec.get("kind") == "film":
        rec["fidelity"] = {**(rec.get("fidelity") or {}), **film_fidelity(rec)}
    save_run(rec)
    fidelity.log("note", run=target["id"], film=rid if target["id"] != rid else None, clip=clip, by=who, liked=bool(liked))
    return item


def approval_blockers(rec):
    """Why a take or film can't be approved yet (the approval rules). Empty: it can be approved."""
    f = rec.get("fidelity") or {}
    why = []
    if rec.get("status") != "done":
        why.append("it isn't finished")
    elif f.get("status") != "done":
        why.append("the fidelity check hasn't finished" if f.get("status") in ("queued", "checking") else
                   "it hasn't been checked against its prompt")
    elif f.get("error"):
        why.append("part of it couldn't be checked")
    elif rec.get("kind") == "film" and film_fidelity(rec)["verdict"] is None:
        why.append("not every clip has been checked")
    left = [c for c in fidelity_items(rec) if c.get("status") in OPEN_FINDING + ("escalated", "ask")]
    if left:
        why.append(f"{len(left)} finding(s) or check(s) still open")
    return why, left


def queue_monitor(rec, again=False):
    n = len(rec.get("parts", [])) or 1
    jid = add_lm_job("monitor", {"id": rec["id"], "again": again}, rec.get("owner", ""), est=0.5 + 0.45 * n)
    rec["fidelity"] = {**(rec.get("fidelity") or {}), "status": "queued", "job": jid}
    save_run(rec)
    return jid


def measure_rules(rid):
    """The review rules (video_rules.py): measured on the files, no language model, so they are saved even when the
    model can't run. Returns the clip sources."""
    import video_rules
    rec = read_run(rid)
    if rec.get("kind") == "film":
        recheck = rec.get("recheck") or {}
        srcs = [source_of(rid, k) for k in range(1, len(rec["parts"]) + 1)]
        for k, src in enumerate(srcs, 1):
            part = read_run(src["run"]["id"])
            pf = part.get("fidelity") or {}
            earlier = pf.get("rules") or [c for c in recheck.get(str(k), []) if c.get("kind") == "rule"]
            pf["rules"] = video_rules.carry(video_rules.clip_rules(src), earlier,
                                            fixed_round=str(k) in recheck or pf.get("round") == 2)
            part["fidelity"] = pf
            save_run(part)
        rec = read_run(rid)
        f = rec.get("fidelity") or {}
        f["film_rules"] = video_rules.carry(video_rules.film_rules(rec, srcs), f.get("film_rules"))
        rec["fidelity"] = f
        save_run(rec)
        return srcs
    src = source_of(rid)
    f = rec.get("fidelity") or {}
    earlier = f.get("rules") or [c for c in rec.get("recheck") or [] if c.get("kind") == "rule"]
    f["rules"] = video_rules.carry(video_rules.clip_rules(src), earlier, fixed_round=bool(rec.get("recheck")))
    rec["fidelity"] = f
    save_run(rec)
    return [src]


def run_monitor(comfy, payload):
    """Review a take or a film against its prompt: first the rules (measured), then the language model's checks.
    Clips already reviewed for the same prompt keep their review (and the owner's decisions on it); a fixed version
    re-checks only the findings it was made to fix."""
    import director, fidelity
    rid = payload["id"]
    rec = read_run(rid)
    rec["fidelity"] = {**(rec.get("fidelity") or {}), "status": "checking", "started": time.time()}
    save_run(rec)
    srcs = measure_rules(rid)
    rec = read_run(rid)
    with director.lm_session(comfy, doing="checking the result against the prompt") as ask:
        if rec.get("kind") == "film":
            recheck, n = rec.get("recheck") or {}, len(rec["parts"])
            changed, failed = set(), []
            for k, src in enumerate(srcs, 1):
                part = read_run(src["run"]["id"])
                pf = part.get("fidelity") or {}
                try:
                    if str(k) in recheck and pf.get("round") != 2:
                        new = fidelity.recheck_clip(ask, src, recheck[str(k)])
                        fidelity.log("recheck", run=part["id"], film=rid, clip=k, fixed=new["counts"]["fixed"],
                                     escalated=new["counts"]["escalated"])
                    elif payload.get("again") or "checks" not in pf or pf.get("prompt") != fidelity.prompt_hash(src["sections"]):
                        new = fidelity.review_clip(ask, src)
                        fidelity.log("review", run=part["id"], film=rid, clip=k, findings=new["counts"]["findings"],
                                     ask=new["counts"]["ask"])
                    else:
                        part["fidelity"] = fidelity.finish(pf)          # the rules may have changed
                        save_run(part)
                        continue
                except Exception as e:                              # one clip's trouble doesn't stop the others
                    failed.append(f"clip {k}: {e}")
                    continue
                new["checks"] = fidelity.carry_human(pf.get("checks", []), new["checks"])
                part["fidelity"] = fidelity.finish({**new, "rules": pf.get("rules", [])})
                save_run(part)
                changed.add(k)
            cont = dict((rec.get("fidelity") or {}).get("continuity") or {})
            if not cont and rec.get("based_on"):                    # a new version: keep what didn't change
                try:
                    cont = dict((read_run(rec["based_on"]).get("fidelity") or {}).get("continuity") or {})
                except Exception:
                    cont = {}
            for k in range(2, n + 1):
                if payload.get("again") or str(k) not in cont or k in changed or k - 1 in changed:
                    try:
                        cont[str(k)] = fidelity.continuity(ask, srcs[k - 2], srcs[k - 1], k)
                    except Exception as e:
                        failed.append(f"clips {k-1}-{k}: {e}")
            rec = read_run(rid)
            rec["fidelity"] = {"status": "done", "at": time.time(), "model": ask.model, "continuity": cont,
                               "film_rules": (rec.get("fidelity") or {}).get("film_rules", [])}
            if failed:
                rec["fidelity"]["error"] = "Not checked: " + "; ".join(failed)[:600]
            rec["fidelity"].update(film_fidelity(rec))
        else:
            src = srcs[0]
            if rec.get("recheck") and (rec.get("fidelity") or {}).get("round") != 2:
                pf = fidelity.recheck_clip(ask, src, rec["recheck"])
                fidelity.log("recheck", run=rid, fixed=pf["counts"]["fixed"], escalated=pf["counts"]["escalated"])
            else:
                pf = fidelity.review_clip(ask, src)
                fidelity.log("review", run=rid, findings=pf["counts"]["findings"], ask=pf["counts"]["ask"])
            rec = read_run(rid)
            pf["checks"] = fidelity.carry_human((rec.get("fidelity") or {}).get("checks", []), pf["checks"])
            rec["fidelity"] = {**fidelity.finish({**pf, "rules": (rec.get("fidelity") or {}).get("rules", [])}),
                               "status": "done"}
    rec.pop("approved", None)
    save_run(rec)
    return {"id": rid, "verdict": rec["fidelity"].get("verdict")}


def fix_under_way(rid, runs=None, skip_job=None):
    """A fix round already started for this run: its job is still waiting or writing, or the fixed version it made
    is in the queue or done. A failed or cancelled version doesn't count, so the round can be tried again."""
    for j in list(JOBS.values()):
        if (j["kind"] == "autofix" and j["payload"].get("id") == rid and j["id"] != skip_job
                and j["status"] in ("waiting", "running")):
            return {"job": j["id"], "status": j["status"]}
    for r in runs if runs is not None else load_runs(300):
        if r.get("fixes") == rid and r.get("status") not in ("error", "cancelled", "lost"):
            return {"run": r["id"], "status": r.get("status")}
    return None


def run_autofix(comfy, payload, owner="", job=None):
    """The one fix round: the open findings (not the ones the owner dismissed) become notes for a fixed prompt, only
    those clips are rendered again, and the new version re-checks only those findings. Clips that were already
    re-checked once are not fixed again automatically: they are the owner's call (notes the owner added are)."""
    import director, fidelity
    rid = payload["id"]
    rec = read_run(rid)
    if fix_under_way(rid, skip_job=job):
        raise ValueError("This already has its fix round: the fixed version is in the queue or done")
    targets = {}
    if rec.get("kind") == "film":
        cont = (rec.get("fidelity") or {}).get("continuity") or {}
        for k, pid in enumerate(rec["parts"], 1):
            pf = read_run(pid).get("fidelity") or {}
            items = [c for c in pf.get("checks", []) + pf.get("owner", []) + pf.get("rules", []) if fix_takes(c, pf)] \
                + [c for c in cont.get(str(k), []) if fix_takes(c, pf, join=True)]
            if items:
                targets[k] = items
    else:
        pf = rec.get("fidelity") or {}
        items = [c for c in pf.get("checks", []) + pf.get("owner", []) + pf.get("rules", []) if fix_takes(c, pf)]
        if items:
            targets[0] = items
    if not targets:
        raise ValueError("Nothing to fix here. A finding that is still wrong after its fix is yours to decide: "
                         "press “Try the fix again” on it, accept it, or add a note of your own"
                         + (" (what is left is an app problem a new prompt can't fix)" if any(
                             c.get("fix") == "pipeline" and c.get("status") in OPEN_FINDING for c in fidelity_items(rec)) else ""))
    reseed = any(c.get("fix") == "render" for items in targets.values() for c in items)   # black or silent: a new seed
    for k in targets:                    # what the owner liked in a clip goes along: kept in the rewrite, then re-checked
        pf = (read_run(rec["parts"][k - 1]) if k else rec).get("fidelity") or {}
        targets[k] = targets[k] + fidelity.liked_of(pf.get("checks", []))
    fixes, changes = {}, {}
    with director.lm_session(comfy, doing="writing fixes for the findings") as ask:
        for k, items in targets.items():
            src = source_of(rid, k) if k else source_of(rid)
            notes = fidelity.fix_notes(items, fidelity.liked_of(items))
            frames = [(c["frame"], str(ROOT / c["frame_file"])) for c in items if c.get("frame_file")][:4] or result_frames(src)
            res = director.fix_prompt(comfy, "h3", src["sections"], abs_refs(src["refs"]), notes, frames,
                                      seconds=src["seconds"], ask=ask, style=src.get("style"))
            fixes[k], changes[k] = res["sections"], res.get("changes", "")
    fidelity.log("autofix", run=rid, clips=sorted(targets),
                 findings=sum(1 for v in targets.values() for c in v if not c.get("liked")))
    keep = lambda items: [{k: c.get(k) for k in ("id", "kind", "want", "seen", "note", "subject", "frame", "verdict",
                                                 "status", "fix", "said", "by", "liked")} for c in items]
    if rec.get("kind") == "film":
        frec = redo_film_clips(comfy, rid, fixes, _CACHE, owner, new_seed=reseed,
                               recheck={k: keep(v) for k, v in targets.items()})
        return {"film": frec["id"], "changes": {str(k): v for k, v in changes.items()}}
    d = {**rec["director"], "takes": 1, "sections": {**rec["director"].get("sections", {}), **fixes[0]},
         "seed": "random" if reseed else rec["values"].get("seed"), "name": (rec["director"].get("name") or "clip") + " fix", "monitor": True}
    new = start_director_run(comfy, d, _CACHE, owner)[0]
    new["recheck"] = keep(targets[0])
    new["fixes"] = rid
    save_run(new)
    return {"runs": [new["id"]], "changes": {"0": changes[0]}}


def update_film(rec):
    if rec["status"] in ("done", "error", "cancelled"):
        return rec
    parts = []
    for rid in rec["parts"]:
        try:
            parts.append(json.loads((RUNS / rid / "run.json").read_text(encoding="utf8")))
        except Exception:
            parts.append({"status": "error", "error": "run record missing"})
    st = [p["status"] for p in parts]
    rec["done_clips"] = st.count("done")
    if "error" in st:
        i = st.index("error")
        rec.update(status="error", error=f"Clip {i + 1} failed: {parts[i].get('error', '')}. Finished clips are kept.")
    elif "cancelled" in st and not any(s in ("waiting", "queued", "running") for s in st):
        rec["status"] = "cancelled"
    elif all(s == "done" for s in st):
        rec["status"] = "stitching"
        save_run(rec)
        files, frames = [], []
        for p in parts:
            vids = [o for o in p.get("outputs", []) if o.lower().endswith((".mp4", ".webm", ".mov"))]
            vids.sort(key=lambda o: ("audio" not in o, o))           # the version with sound first
            if vids:
                files.append(RUNS / p["id"] / vids[0])
                frames.append((p.get("values") or {}).get("frames") or 0)
        try:
            out = f"{rec['workflow']}.mp4"
            cuts = chain_cuts(frames) if rec.get("chain") and all(frames) and len(files) == len(parts) else None
            stitch(files, RUNS / rec["id"] / out, rec["values"]["size"], cuts)
            try:
                track = soundtrack_of(rec.get("director") or {})
                if track and len(files) == len(parts):
                    lay_soundtrack(RUNS / rec["id"] / out, track)
            except Exception as e:                     # the film still has the clips' own copy of the sound
                note(f"film  {rec['id']}  original soundtrack not laid over the joined film: {e}")
            rec.update(status="done", outputs=[out], finished_at=time.time())
        except Exception as e:
            rec.update(status="error", error=f"Joining the clips failed: {e}")
    else:
        rec["status"] = "running" if "running" in st or "done" in st else "queued"
        if rec["status"] == "running":
            rec.setdefault("started_at", min((p.get("started_at") or time.time()) for p in parts
                                             if p["status"] in ("running", "done")))
    save_run(rec)
    return rec


DRAFTS = ROOT / "drafts"
_draft_lock = threading.Lock()


def clean_name(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w .'-]", "", str(s or ""))).strip()[:24]


def name_key(s):
    return clean_name(s).lower()


def draft_dir(owner):
    """Each person's drafts live in drafts/people/<name>/ and follow them across devices. The drafts from before
    there were names stay in drafts/ (the PC and home network still see their snapshots)."""
    if not clean_name(owner):
        return DRAFTS
    d = DRAFTS / "people" / re.sub(r"[^\w-]+", "_", name_key(owner))
    with _draft_lock:
        d.mkdir(parents=True, exist_ok=True)
        if not (d / "name.txt").is_file():           # keep the spelling they first chose ("Ann", not a later "ann")
            (d / "name.txt").write_text(clean_name(owner), encoding="utf8")
    return d


def people_names():
    names = {}
    for f in (DRAFTS / "people").glob("*/name.txt") if (DRAFTS / "people").exists() else []:
        n = f.read_text(encoding="utf8").strip()
        names[n.lower()] = n
    for r in load_runs(200):
        if clean_name(r.get("owner")):
            names.setdefault(name_key(r["owner"]), clean_name(r["owner"]))
    return sorted(names.values(), key=str.lower)


def draft_get(snap_id=None, owner="", old_too=False):
    """This person's current Director draft (shared by their devices), or one saved snapshot, plus the snapshot list.
    old_too: also list the snapshots from before there were names (ids "old/...")."""
    base = draft_dir(owner)
    base.mkdir(parents=True, exist_ok=True)
    if snap_id:
        folder = DRAFTS if snap_id.startswith("old/") and old_too else base
        p = folder / "history" / pathlib.Path(snap_id).name
        return json.loads(p.read_text(encoding="utf8")) if p.is_file() else None
    cur = base / "current.json"
    hist = []
    sources = [(base, "")] + ([(DRAFTS, "old/")] if old_too and base != DRAFTS else [])
    for folder, pre in sources:
        for p in sorted((folder / "history").glob("*.json"), reverse=True)[:60]:
            try:
                d = json.loads(p.read_text(encoding="utf8"))
                saved = d.get("updated", 0)
                while isinstance(saved, dict):               # a snapshot whose date was saved wrapped: {"updated": t}
                    saved = saved.get("updated", 0)
                hist.append({"id": pre + p.name, "saved": saved if isinstance(saved, (int, float)) else 0,
                             "why": (d.get("_why", "") + (" · from before names" if pre else "")).strip(" ·"),
                             "idea": (d.get("idea") or "")[:120], "refs": len(d.get("refs") or [])})
            except Exception:
                pass
    hist.sort(key=lambda h: -h["saved"])
    return {"draft": json.loads(cur.read_text(encoding="utf8")) if cur.is_file() else None, "history": hist[:80]}


def reviewers_file():                     # who accepts completed drafts: one name per line
    return DRAFTS / "reviewers.txt"


def published_dir():
    return DRAFTS / "published"


def reviewers():
    if not reviewers_file().is_file():
        DRAFTS.mkdir(parents=True, exist_ok=True)
        reviewers_file().write_text("Captain_Demo\n", encoding="utf8")      # the Director's owner
    return {name_key(n) for n in reviewers_file().read_text(encoding="utf8").splitlines() if n.strip()}


def is_reviewer(who):
    return bool(clean_name(who)) and name_key(who) in reviewers()


def draft_stage(action, who, of="", note=""):
    """Move a draft along its work stream. of: whose draft (a reviewer acting on someone else's); default your own.
    Returns the saved draft (and the published record when publishing)."""
    import stages
    owner = clean_name(of) or clean_name(who)
    if not owner:
        raise ValueError("Pick your name first")
    cur = draft_dir(owner) / "current.json"
    if not cur.is_file():
        raise ValueError(f"{owner} has no draft")
    d = json.loads(cur.read_text(encoding="utf8"))
    role = ("author" if name_key(owner) == name_key(who) else "") + (" reviewer" if is_reviewer(who) else "")
    if not role.strip():
        raise ValueError("That is someone else's draft")
    d = stages.apply(d, action, clean_name(who), role, note)
    out = {}
    if action == "publish":
        rec = stages.published_record(d, owner, clean_name(who))
        published_dir().mkdir(parents=True, exist_ok=True)
        (published_dir() / f"{rec['id']}.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf8")
        d["published_id"] = rec["id"]
        out["published"] = rec
    with _draft_lock:
        cur.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf8")
    draft_put(d, why=f"{action.replace('_', ' ')} by {clean_name(who)}", owner=owner)   # a snapshot of each step
    return {"draft": d, **out}


def board_images(board, limit=8):
    """The storyboard's stills, in clip order (paths the page can show)."""
    return [c["image"] for c in ((board or {}).get("cards") or []) if isinstance(c, dict) and c.get("image")][:limit]


def to_review():
    """Completed drafts waiting for the reviewer, briefly."""
    out = []
    for f in (DRAFTS / "people").glob("*/current.json") if (DRAFTS / "people").exists() else []:
        try:
            d = json.loads(f.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        if d.get("status") != "complete":
            continue
        nf = f.parent / "name.txt"
        sent = next((e for e in reversed(d.get("stage_log") or []) if e.get("action") == "complete"), {})
        out.append({"name": nf.read_text(encoding="utf8").strip() if nf.is_file() else f.parent.name,
                    "title": d.get("name") or "", "pmode": d.get("pmode", "shot"), "version": d.get("version", 1),
                    "refs": len(d.get("refs") or []), "idea": (d.get("idea") or "")[:300],
                    "prompt": ((d.get("still") or {}).get("prompt") if d.get("pmode") == "still"
                               else (d.get("sections") or {}).get("shot") or "")[:600],
                    "clips": [c.get("title", "") for c in (d.get("film") or {}).get("clips") or []],
                    "board": board_images(d.get("storyboard")),
                    "at": sent.get("at", d.get("updated", 0))})
    return sorted(out, key=lambda x: x["at"])


def published_list(include_archived=False):
    out = []
    for f in published_dir().glob("*.json") if published_dir().exists() else []:
        try:
            rec = json.loads(f.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        if rec.get("status") == "archived" and not include_archived:
            continue
        d = rec.get("draft") or {}
        out.append({k: rec.get(k) for k in ("id", "title", "author", "version", "status", "published_at",
                                            "accepted_by", "from", "pmode")}
                   | {"refs": len(d.get("refs") or []), "labelled": sum(bool((r.get("labels") or r.get("role") or "").strip())
                                                                        for r in d.get("refs") or []),
                      "idea": (d.get("idea") or (d.get("still") or {}).get("prompt") or "")[:140],
                      "board": board_images(rec.get("storyboard"))})
    # newest version of each title first; older versions after it
    return sorted(out, key=lambda x: -(x.get("published_at") or 0))


def published_get(pid):
    p = published_dir() / f"{pathlib.Path(str(pid)).name}.json"
    return json.loads(p.read_text(encoding="utf8")) if p.is_file() else None


def published_archive(pid, who, archive=True):
    if not is_reviewer(who):
        raise ValueError("Only the reviewer can archive a published version")
    rec = published_get(pid)
    if not rec:
        raise ValueError("No such published version")
    rec["status"] = "archived" if archive else "published"
    (published_dir() / f"{rec['id']}.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf8")
    return rec


def draft_put(draft, why="", owner="", fresh=False):
    """Save the draft as current. Also keep a snapshot: always when `why` is given (e.g. replaced on a device,
    before a render), otherwise at most every 2 minutes. Keeps the newest 300 snapshots.
    The stage (status, version...) is the server's: kept from the saved copy (fresh: Start new resets it)."""
    import stages
    base = draft_dir(owner)
    with _draft_lock:
        base.mkdir(parents=True, exist_ok=True)
        h = base / "history"
        h.mkdir(exist_ok=True)
        cur = base / "current.json"
        old = None
        if cur.is_file() and not why:
            try:
                old = json.loads(cur.read_text(encoding="utf8"))
            except ValueError:
                old = None
        if not why:
            draft = stages.merge(draft, old, fresh_start=fresh)
        stamp = draft.get("updated")                 # a number; anything else (an old page sent a wrapped one) is now
        draft = {**draft, "updated": stamp if isinstance(stamp, (int, float)) and stamp else time.time()}
        if old and stages.status_of(old) != stages.status_of(draft):
            draft["updated"] = max(draft["updated"], time.time())    # the page picks up the change of stage
        body = json.dumps(draft, indent=1, ensure_ascii=False)
        if not why:
            (base / "current.json").write_text(body, encoding="utf8")
        snaps = sorted(h.glob("*.json"))
        last = snaps[-1] if snaps else None
        content = lambda d: {k: d.get(k) for k in ("refs", "idea", "sections")}
        same = last and content(json.loads(last.read_text(encoding="utf8"))) == content(draft)
        if not same and (why or not last or time.time() - last.stat().st_mtime > 120):
            name = time.strftime("%Y%m%d-%H%M%S") + f"_{uuid.uuid4().hex[:4]}.json"
            (h / name).write_text(json.dumps({**draft, "_why": why}, indent=1, ensure_ascii=False), encoding="utf8")
            for old in sorted(h.glob("*.json"))[:-300]:
                old.unlink()
        return draft["updated"]


LIVE = ("queued", "waiting", "running", "stitching")


def projects_of(owner):
    """This person's closed projects, oldest first: [{id, name, closed_at}]. A project is a stretch of their time:
    a run belongs to the first project closed after it was queued, so nothing in runs/ is moved or rewritten."""
    if not clean_name(owner):
        return []
    f = draft_dir(owner) / "projects.json"
    try:
        return sorted(json.loads(f.read_text(encoding="utf8")), key=lambda p: p["closed_at"])
    except (OSError, ValueError):
        return []


def project_for(projects, t):
    return next((p["id"] for p in projects if t <= p["closed_at"]), None)


def runs_for(me, limit, is_open=(), at_pc=False, can_see=lambda r: True):
    """The runs list for one person: the newest `limit` runs that are not put away with a closed project, plus every
    run of the projects in `is_open` (marked "_project"). Also their past projects, newest first, with run counts.
    Only their own finished runs are put away (at the PC, also the runs from before names)."""
    projects, is_open = projects_of(me), set(is_open)
    runs, shown, counts = [], 0, {}
    for r in load_runs(5000 if projects else limit * 6):
        if not can_see(r):
            continue
        own = name_key(r["owner"]) == name_key(me) if r.get("owner") else at_pc
        pid = project_for(projects, r.get("queued_at") or 0) if own and r.get("status") not in LIVE else None
        if pid:
            counts[pid] = counts.get(pid, 0) + (not r.get("film"))       # a film counts once, not once per clip
            if pid in is_open:
                runs.append({**r, "_project": pid})
        elif shown < limit:
            runs.append(r)
            shown += 1
    return runs, [{**p, "runs": counts.get(p["id"], 0)} for p in reversed(projects)]


def _projects_save(base, projects):          # called holding _draft_lock, which draft_dir() takes too: pass the folder
    f = base / "projects.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(projects, indent=1, ensure_ascii=False), encoding="utf8")
    os.replace(tmp, f)


def project_close(owner, name=""):
    """Put the open draft and every run made so far away as one past project. Nothing is deleted."""
    if not clean_name(owner):
        raise ValueError("Pick your name first: projects belong to a person.")
    busy = [r for r in load_runs(400) if r.get("status") in LIVE and name_key(r.get("owner") or "") == name_key(owner)]
    if busy:
        raise ValueError(f"{len(busy)} of your runs are still waiting or rendering. Let them finish or cancel them first.")
    base, before = draft_dir(owner), projects_of(owner)
    pid = time.strftime("%Y%m%d-%H%M%S") + f"_{uuid.uuid4().hex[:4]}"
    name = re.sub(r"\s+", " ", str(name or "")).strip()[:60] or "Project closed " + time.strftime("%b %d, %H:%M").replace(" 0", " ")
    with _draft_lock:
        cur = base / "current.json"
        if cur.is_file():                        # its draft is kept whole, apart from the 300 snapshots that roll over
            (base / "projects").mkdir(exist_ok=True)
            shutil.copyfile(cur, base / "projects" / f"{pid}.json")
        rec = {"id": pid, "name": name, "closed_at": time.time()}
        _projects_save(base, before + [rec])
    note(f"project  {owner}  closed {pid}")
    return rec


def project_reopen(owner, pid):
    """Undo a close: its runs are back in the open project, and its draft is handed back to be loaded."""
    projects = projects_of(owner)
    if not any(p["id"] == pid for p in projects):
        raise ValueError("No such project.")
    base = draft_dir(owner)
    try:
        draft = json.loads((base / "projects" / f"{pathlib.Path(pid).name}.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        draft = None
    with _draft_lock:
        _projects_save(base, [p for p in projects if p["id"] != pid])
    note(f"project  {owner}  reopened {pid}")
    return {"draft": draft}


def save_run(rec):
    with _lock:
        (RUNS / rec["id"] / "run.json").write_text(json.dumps(rec, indent=2), encoding="utf8")


def load_runs(limit=40):
    out = []
    for d in sorted(RUNS.glob("*/run.json"), reverse=True)[:limit] if RUNS.exists() else []:
        try:
            out.append(json.loads(d.read_text(encoding="utf8")))
        except ValueError:
            pass
    return out


def output_files(hist_entry):
    files = []
    for out in hist_entry.get("outputs", {}).values():
        for group in ("gifs", "videos", "images", "audio"):
            for it in out.get(group, []) or []:
                if not isinstance(it, dict):
                    continue
                if it.get("fullpath"):
                    p = pathlib.Path(it["fullpath"])
                else:
                    p = COMFY_DIR / it.get("type", "output") / it.get("subfolder", "") / it.get("filename", "")
                if it.get("type") == "temp" and group == "images":
                    continue                                   # previews, not results
                if p.is_file():
                    files.append(p)
    return list(dict.fromkeys(files))


def update_run(comfy, rec, queue=None):
    """Check one unfinished run; copy its outputs into its run folder when done."""
    if rec["status"] in ("done", "error", "cancelled", "waiting"):     # waiting: not sent to ComfyUI yet
        return rec
    h = comfy.json(f"/history/{rec['prompt_id']}").get(rec["prompt_id"])
    if h:
        st = h.get("status", {})
        if st.get("status_str") == "error":
            msgs = [m[1] for m in st.get("messages", []) if m[0] == "execution_error"]
            rec["status"] = "error"
            rec["error"] = "; ".join(f"{m.get('node_type', '')}: {m.get('exception_message', '')}".strip() for m in msgs) \
                or "failed"
        elif st.get("completed"):
            d = RUNS / rec["id"]
            rec["outputs"] = []
            for p in output_files(h):
                dst = d / p.name
                if not dst.exists():
                    shutil.copyfile(p, dst)
                rec["outputs"].append(p.name)
            rec["status"] = "done"
            rec["finished_at"] = time.time()
    else:
        q = queue or comfy.json("/queue")
        running = [x[1] for x in q.get("queue_running", [])]
        pending = sorted(q.get("queue_pending", []), key=lambda x: x[0])
        pend_ids = [x[1] for x in pending]
        if rec["prompt_id"] in running:
            rec["status"] = "running"
            rec.setdefault("started_at", time.time())
        elif rec["prompt_id"] in pend_ids:
            rec["status"] = "queued"
            rec["ahead"] = pend_ids.index(rec["prompt_id"]) + len(running)
        elif time.time() - rec.get("submitted_at", rec["queued_at"]) > 30:
            rec["status"] = "cancelled"            # no longer queued and never finished
    save_run(rec)
    return rec


# ---------------------------------------------------------------- the shared GPU queue
# Everything that needs the GPU waits here and goes to it one job at a time:
#  * language-model jobs (Write prompt, Plan scenes) go first: they take about a minute and someone is waiting
#    at the screen. At most 2 in a row while renders wait, so renders can't be starved.
#  * renders take turns between people: whoever had the GPU least recently goes next, and each person's own
#    renders keep their order. A 6-clip film doesn't block someone else's single take for half an hour.
# ComfyUI only ever gets one job at a time, so the order can still change up to the moment a job starts.
LM_EST = 1.5                     # minutes for load + write + unload
JOBS = {}                        # language-model jobs, in memory: {id: {...}}
LAST_TURN = {}                   # name key -> time their last job got the GPU
_q_lock = threading.RLock()
_q = {"lm_running": None, "lm_streak": 0}
LM_LABEL = {"write": "Write prompt", "plan": "Plan scenes", "fix": "Write a fix", "monitor": "Fidelity check",
            "autofix": "Fix the findings", "iterate": "Iterate: next round", "still": "Write a still prompt",
            "label": "Suggest labels"}


def lm_label(j):
    """What a language-model job is, and what it works on: 'Fidelity check · Biscuit not for sale v2'."""
    if "label" not in j:
        p, what = j.get("payload") or {}, ""
        try:
            if p.get("title"):
                what = p["title"]
            elif p.get("id"):
                what = read_run(p["id"]).get("workflow", "")
            elif p.get("idea"):
                words = str(p["idea"]).split()
                what = " ".join(words[:8]) + ("…" if len(words) > 8 else "")
        except Exception:
            pass
        j["label"] = LM_LABEL.get(j["kind"], j["kind"]) + (f" · {what.replace('_', ' ')}" if what else "")
    return j["label"]


def _queue_items():
    lm = [{"type": "lm", "id": j["id"], "owner": j["owner"], "est": j.get("est", LM_EST), "queued_at": j["created"],
           "label": lm_label(j)}
          for j in sorted(JOBS.values(), key=lambda j: j["created"]) if j["status"] == "waiting"]
    renders = [{"type": "render", "id": r["id"], "owner": r.get("owner", ""), "est": r.get("estimate_min") or 3,
                "queued_at": r["queued_at"], "label": r.get("workflow", ""), "film": r.get("film"), "clip": r.get("clip")}
               for r in load_runs(300) if r["status"] == "waiting"]
    return lm, renders


def queue_order(extra=None):
    """Every waiting job, in the order it will get the GPU. extra: a pretend render, to tell someone when theirs
    would start."""
    lm, renders = _queue_items()
    if extra:
        renders.append(extra)
    per = {}
    for r in sorted(renders, key=lambda r: r["queued_at"]):
        per.setdefault(name_key(r["owner"]), []).append(r)
    turn = dict(LAST_TURN)
    seq = max(list(turn.values()) + [time.time()])
    out = list(lm)
    while per:
        o = min(per, key=lambda k: (turn.get(k, 0), per[k][0]["queued_at"]))
        out.append(per[o].pop(0))
        if not per[o]:
            del per[o]
        seq += 1
        turn[o] = seq
    return out


def gpu_now():
    """What has the GPU now, and about how many minutes until it is free."""
    now, left = [], 0.0
    j = JOBS.get(_q["lm_running"] or "")
    if j:
        el = (time.time() - j.get("started", time.time())) / 60
        now.append({"type": "lm", "id": j["id"], "owner": j["owner"], "label": lm_label(j)})
        left += max(0.3, j.get("est", LM_EST) - el)
    for r in load_runs(300):
        if r["status"] in ("running", "queued") and r.get("kind") != "film":
            est = r.get("estimate_min") or 3
            el = (time.time() - r.get("started_at", time.time())) / 60 if r["status"] == "running" else 0
            now.append({"type": "render", "id": r["id"], "owner": r.get("owner", ""), "label": r.get("workflow", ""),
                        "status": r["status"], "film": r.get("film")})
            left += max(0.5, est - el)
    return now, left


def queue_view(owner=None):
    with _q_lock:
        now, left = gpu_now()
        t, items = left, []
        for x in queue_order():
            items.append({k: x.get(k) for k in ("type", "id", "owner", "label", "est", "film", "clip")} |
                         {"starts_in": round(t, 1)})
            t += x["est"]
        mine = None
        if owner is not None:
            t2 = left
            for x in queue_order({"type": "render", "id": "_new", "owner": owner, "est": 0, "queued_at": time.time()}):
                if x["id"] == "_new":
                    mine = round(t2, 1)
                    break
                t2 += x["est"]
        if owner is not None:                         # other people's work: that it waits, not what it is
            hide = lambda x: x if name_key(x.get("owner") or "") == name_key(owner) else \
                {**x, "label": "Someone else's work", "id": "", "film": None, "owner": "someone"}
            items = [hide(x) for x in items]
            now = [hide(x) for x in now] if isinstance(now, list) else now
        return {"now": now, "items": items, "free_in": round(t, 1), "next_for_me": mine,
                "people": len({name_key(x["owner"]) for x in items})}


def add_lm_job(kind, payload, owner, est=None):
    jid = uuid.uuid4().hex[:10]
    with _q_lock:
        for k in [k for k, j in JOBS.items() if j["status"] in ("done", "error", "cancelled")
                  and time.time() - j.get("finished", 0) > 3600]:
            del JOBS[k]
        JOBS[jid] = {"id": jid, "kind": kind, "owner": owner, "payload": payload, "status": "waiting",
                     "created": time.time(), "est": est or LM_EST}
    return jid


def job_view(jid):
    j = JOBS.get(jid)
    if not j:
        return {"status": "gone", "error": "This job is no longer known (the runner was restarted). Press the button again."}
    out = {k: j.get(k) for k in ("id", "kind", "owner", "status", "error", "result", "created", "started")}
    if j["status"] == "waiting":
        v = queue_view()
        pos = next((i for i, x in enumerate(v["items"]) if x["id"] == jid), None)
        if pos is not None:
            out.update(ahead=pos + len(v["now"]), starts_in=v["items"][pos]["starts_in"])
    return out


def _run_lm_job(comfy, job):
    import director
    try:
        p = job["payload"]
        if not director.is_writer(p.get("model")):   # the page may ask for one writer for this job; else the PC's choice
            p = {**p, "model": None}
        refs = abs_refs(p.get("refs", []))
        style = styles.pick(p.get("style"), p.get("genre"), p.get("strength", "full"))
        if job["kind"] == "write":
            res = director.write_prompt(comfy, p.get("idea", ""), refs, p.get("model"), style=style)
        elif job["kind"] == "label":
            res = director.label_refs(comfy, refs, p.get("model"))
        elif job["kind"] == "still":
            res = director.write_still(comfy, p.get("idea", ""), refs, p.get("model"), style=style)
        elif job["kind"] == "fix":
            res = director.fix_prompt(comfy, p["target"], p["sections"], refs, p.get("notes", ""), p.get("frames", []),
                                      p.get("plain", ""), p.get("seconds"), style=style)
        elif job["kind"] == "monitor":
            res = run_monitor(comfy, p)
        elif job["kind"] == "autofix":
            res = run_autofix(comfy, p, job["owner"], job=job["id"])
        elif job["kind"] == "iterate":
            res = iterate.step(comfy, p["id"])
        else:
            res = director.plan_film(comfy, p.get("idea", ""), refs, p.get("model"), p.get("max_seconds", 10), style=style)
            page_path = {director.path_key(r["path"]): r["path"] for r in p.get("refs", [])}   # paths as the page wrote them
            for c in res["clips"]:
                c["refs"] = [page_path.get(director.path_key(x), x) for x in c.get("refs", [])]
        job.update(status="done", result=res)
    except Exception as e:
        job.update(status="error", error=str(e))
        note(f"writer  {job['kind']}  {job.get('owner') or '-'}  failed: {type(e).__name__}: {str(e)[:500]}")
        if job["kind"] == "iterate":                # a round that fails ends the iteration (no endless retries)
            try:
                rec = read_run(job["payload"]["id"])
                if (rec.get("iterate") or {}).get("status") == "running":
                    iterate._finish(rec, "failed", f"A round failed: {e}")
            except Exception:
                pass
        if job["kind"] == "monitor":                  # show the failure on the run, with a way to try again
            try:
                rec = read_run(job["payload"]["id"])
                rec["fidelity"] = {**(rec.get("fidelity") or {}), "status": "error", "error": str(e)}
                save_run(rec)
            except Exception:
                pass
    finally:
        job["finished"] = time.time()
        _q["lm_running"] = None


def _submit(comfy, rid):
    import director
    p = RUNS / rid / "run.json"
    rec = json.loads(p.read_text(encoding="utf8"))
    if rec["status"] != "waiting":
        return
    after = (rec.get("chain") or {}).get("after")
    if after:                                        # a chained clip continues from the clip before it
        try:
            prev = read_run(after)
        except Exception:
            prev = {"status": "error"}
        if prev.get("status") in ("error", "cancelled"):
            rec.update(status="cancelled", error=f"Not made: clip {rec['chain']['shot'] - 1}, which it continues from, "
                                                 "failed or was stopped")
            save_run(rec)
            return
    if any(m.get("state") == "loaded" for m in (director.lm_models() or [])):
        director.set_phase("handover", "unloading the language model")
        try:
            director.lm_unload_all()                 # the video model needs the whole GPU
        finally:
            director.set_phase("", "")
    try:
        pid = comfy.queue(json.loads((RUNS / rid / "graph_api.json").read_text(encoding="utf8")), "comfy_runner")
        rec.update(prompt_id=pid, status="queued", submitted_at=time.time())
    except Exception as e:
        rec.update(status="error", error=str(e))
    save_run(rec)


def dispatch_once(comfy):
    with _q_lock:
        if _q["lm_running"] or _q.get("updating"):   # updating: files are changing and ComfyUI restarts; jobs wait
            return
        q = comfy.json("/queue")
        if q["queue_running"] or q["queue_pending"]:
            return                                   # one job at a time; also waits for anything queued in ComfyUI itself
        if any(r["status"] == "queued" and time.time() - r.get("submitted_at", 0) < 15 for r in load_runs(60)):
            return                                   # just sent; ComfyUI may not list it yet
        order = queue_order()
        if not order:
            return
        lm = [x for x in order if x["type"] == "lm"]
        renders = [x for x in order if x["type"] == "render"]
        if lm and not (renders and _q["lm_streak"] >= 2):
            job = JOBS[lm[0]["id"]]
            job.update(status="running", started=time.time())
            _q["lm_running"], _q["lm_streak"] = job["id"], _q["lm_streak"] + 1
            LAST_TURN[name_key(job["owner"])] = time.time()
            threading.Thread(target=_run_lm_job, args=(comfy, job), daemon=True).start()
            return
        nxt = renders[0]
        _q["lm_streak"] = 0
        LAST_TURN[name_key(nxt["owner"])] = time.time()
        _submit(comfy, nxt["id"])


# ---------------------------------------------------------------- updates: what one needs from the Director
# The nodes a film chain and a soundtrack add to the base workflow (the workflow files give the rest).
UPDATE_NODES = ("H3ClownShotCounter", "GeiruLoadLatent", "H3ClownContextExperimental", "H3ClownContextNoise",
                "H3ClownKeyframe", "GeiruKeystoneAttention", "GeiruSaveLatent", "GeiruAudioSplitter", "PrimitiveInt")


def comfy_process():
    """The running ComfyUI (the outermost process of it) and its command line, or (None, None)."""
    import psutil
    main = (COMFY_DIR / "main.py").resolve()
    found = []
    for p in psutil.process_iter(["name", "cmdline", "ppid"]):
        try:
            if "python" in (p.info["name"] or "").lower() and any(
                    a.lower().endswith("main.py") and pathlib.Path(a).resolve() == main for a in p.info["cmdline"] or []):
                found.append(p)
        except (OSError, psutil.Error):
            pass
    pids = {p.pid for p in found}
    top = [p for p in found if p.info["ppid"] not in pids]      # the venv's python starts the real one as its child
    return (top[0], top[0].info["cmdline"]) if top else (None, None)


def start_comfy(cmd):
    """Start ComfyUI as a process of its own (created through Windows' management service, so it is not a child of
    the Director and outlives a restart of it). Its output goes to logs/comfyui.log."""
    import subprocess
    LOG.parent.mkdir(exist_ok=True)
    line = f'cmd /c "{subprocess.list2cmdline(cmd)} >> "{LOG.parent / "comfyui.log"}" 2>&1"'
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
          "@{CommandLine=$env:DIRECTOR_RUN; CurrentDirectory=$env:DIRECTOR_CWD}; exit $r.ReturnValue")
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True,
                       timeout=60, env={**os.environ, "DIRECTOR_RUN": line, "DIRECTOR_CWD": str(ROOT)})
    if p.returncode:
        raise RuntimeError(f"ComfyUI could not be started: {(p.stderr or p.stdout).strip()[-200:] or p.returncode}")


class UpdateHooks:
    def __init__(self, comfy):
        self.comfy = comfy

    def busy(self):
        if _q["lm_running"] or queue_order():
            return "Something is waiting or running in the Director's queue. Update when it is empty."
        try:
            q = self.comfy.json("/queue")
            if q["queue_running"] or q["queue_pending"]:
                return "ComfyUI is rendering. Update when it has finished."
        except Exception:
            pass                                     # ComfyUI is off: an update may be what brings it back
        return ""

    def pause(self, on):
        with _q_lock:
            _q["updating"] = bool(on)

    def restart_comfy(self, say):
        import psutil
        import subprocess
        import updates
        proc, cmd = comfy_process()
        if cmd:
            updates._save(comfy_cmd=cmd)             # remembered, so a ComfyUI that is off can still be started
        else:
            cmd = updates.load().get("comfy_cmd")
        if not cmd:
            raise RuntimeError("ComfyUI is not running and was never started while the Director watched. Start it, then try again.")
        if proc:
            say("stopping it")
            tree = proc.children(recursive=True) + [proc]
            for p in tree:
                try:
                    p.terminate()
                except psutil.Error:
                    pass
            for p in psutil.wait_procs(tree, timeout=20)[1]:
                try:
                    p.kill()
                except psutil.Error:
                    pass
        say("starting it")
        start_comfy(cmd)
        t0 = time.time()
        while time.time() - t0 < 300:
            try:
                self.comfy.json("/system_stats")
                return
            except Exception:
                time.sleep(3)
        raise RuntimeError("ComfyUI did not come back within 5 minutes. Its output is in logs/comfyui.log.")

    def test_nodes(self, say):
        import director
        tests = []
        say("are all the nodes there")
        try:
            have = self.comfy.json("/object_info")
            need = set(UPDATE_NODES)
            for d in WF_DIRS:
                for f in d.glob("*.json"):
                    try:
                        need |= {v["class_type"] for v in load_graph(f).values()}
                    except Exception:
                        pass                             # an editor workflow, or not a workflow
            missing = sorted(n for n in need if n not in have)
            tests.append({"name": "Every node the Director uses is there", "ok": not missing,
                          "detail": f"missing: {', '.join(missing)}" if missing else f"{len(need)} node types"})
        except Exception as e:
            tests.append({"name": "Every node the Director uses is there", "ok": False, "detail": str(e)[:300]})
        if tests[-1]["ok"]:
            say("rendering a short test clip")
            t0 = time.time()
            try:
                tests.append({"name": "A short test clip renders", "ok": True,
                              "detail": f"{self.smoke_render(director)} in {round(time.time() - t0)} s"})
            except Exception as e:
                tests.append({"name": "A short test clip renders", "ok": False, "detail": str(e)[:300]})
        return tests

    def smoke_render(self, director):
        """Render 3 seconds at preview size from a generated test card; raise when it fails. Leaves nothing behind."""
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            card = pathlib.Path(tmp) / "zz_update_test_card.png"
            subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=768x432:d=1",
                            "-frames:v", "1", str(card)], check=True, capture_output=True)
            director.lm_unload_all()
            prompt = director.compose({"summary": "[reference generation] A colourful test card on a screen in a dark room.",
                                       "sound": "A low electric hum.",
                                       "shot": "[Shot 1] At 00:00.000, the screen showing <Picture 1> glows while the camera slowly pushes in."})
            g = director.build_graph(self.comfy, [{"path": str(card), "kind": "image", "role": "Test card"}], prompt,
                                     "preview", 3, 5, "director/zz_update_test", {}, accel=False)
            pid = self.comfy.queue(g, "update-test")
        t0 = time.time()
        while time.time() - t0 < 900:
            h = self.comfy.json(f"/history/{pid}").get(pid)
            if h:
                st = h.get("status", {})
                files = output_files(h)
                try:
                    if st.get("status_str") == "error":
                        msgs = [m[1] for m in st.get("messages", []) if m[0] == "execution_error"]
                        raise RuntimeError("; ".join(f"{m.get('node_type', '')}: {m.get('exception_message', '')}".strip()
                                                     for m in msgs) or "the render failed")
                    vids = [p for p in files if p.suffix.lower() == ".mp4" and p.is_file() and p.stat().st_size > 20000]
                    if not vids:
                        raise RuntimeError("the render finished without a video")
                    return f"{len(vids)} video file{'s' if len(vids) > 1 else ''}"
                finally:
                    for p in [*files, COMFY_DIR / "input" / "zz_update_test_card.png",
                              *(COMFY_DIR / "output" / "director").glob("zz_update_test_*")]:
                        pathlib.Path(p).unlink(missing_ok=True)
            time.sleep(4)
        raise RuntimeError("the test render did not finish within 15 minutes")

    def test_model(self, lms_id, say):
        import director
        if not lms_id:
            return []                                # not one of the Director's writers: the checksum is its test
        say("loading it and asking one question")
        t0 = time.time()
        try:
            with director.lm_session(self.comfy, lms_id, "testing the update") as ask:
                got = ask("You answer with JSON only.", 'Reply with exactly this JSON: {"ok": true}', 60, 0.0)
            return [{"name": "The model loads and answers in the expected form", "ok": isinstance(got, dict),
                     "detail": f"{round(time.time() - t0)} s"}]
        except Exception as e:
            return [{"name": "The model loads and answers in the expected form", "ok": False, "detail": str(e)[:300]}]


# ---------------------------------------------------------------- command line
def cmd_list(a):
    for w in list_workflows():
        print(f"  {w['name']:<45} {'ready' if w['ok'] else 'needs Export (API)'}")


def cmd_inspect(a):
    g = load_graph(find_workflow(a.workflow))
    print(f"{a.workflow}: {len(g)} nodes. Change any of these with --set KEY=VALUE\n")
    for f in fields(g):
        v = f["value"]
        if isinstance(v, str):
            v = v.replace("\n", " ")
            v = v[:90] + "..." if len(v) > 90 else v
        print(f"  {f['key']:<22} {f['kind']:<7} {f['title'][:34]:<34} {v}")


def parse_sets(g, sets):
    values = {}
    for s in sets:
        if "=" not in s:
            sys.exit(f"--set needs KEY=VALUE, got {s!r}")
        k, v = s.split("=", 1)
        for key in resolve(g, k.strip()):
            values[key] = v
    return values


def cmd_run(a):
    comfy = Comfy(a.server)
    g = load_graph(find_workflow(a.workflow))
    values = parse_sets(g, a.set)
    runs = start_run(comfy, a.workflow, values, a.count)
    for r in runs:
        print(f"queued {r['id']}  ({', '.join(f'{k}={str(v)[:40]}' for k, v in r['values'].items()) or 'as saved'})")
    if a.no_wait:
        return
    t0 = time.time()
    left = list(runs)
    while left:
        q = comfy.json("/queue")
        for r in list(left):
            update_run(comfy, r, q)
            if r["status"] in ("done", "error", "cancelled"):
                left.remove(r)
                where = RUNS / r["id"]
                print(f"\n{r['id']}: {r['status']} {r['error']}" + "".join(f"\n   {where / o}" for o in r["outputs"]))
        if left:
            print(f"\r  {int(time.time() - t0)} s, {len(left)} run(s) to finish   ", end="", flush=True)
            time.sleep(5)


# ---------------------------------------------------------------- web page
def cmd_ui(a):
    import director
    comfy = Comfy(a.server)
    cache = _CACHE
    UPLOADS.mkdir(exist_ok=True)

    def watcher():
        while True:
            try:
                live = [r for r in load_runs(120) if r["status"] in ("queued", "running", "stitching")]
                if live:
                    q = comfy.json("/queue")
                    for r in [r for r in live if r.get("kind") != "film"]:
                        update_run(comfy, r, q)
                    for r in [r for r in live if r.get("kind") == "film"]:   # after its clips were updated
                        update_film(r)
                    for r in live:                   # just finished: the fidelity monitor checks it
                        if (r["status"] == "done" and r.get("monitor") and not r.get("film")
                                and r.get("kind") in ("director", "film") and not r.get("fidelity")):
                            queue_monitor(r)
                iterate.tick()                       # an iteration whose version is checked: its next round
                for r in load_runs(80):              # a check lost in a restart: say so, with a way to run it again
                    f = r.get("fidelity") or {}
                    if f.get("status") in ("queued", "checking") and f.get("job") not in JOBS:
                        r["fidelity"] = {**f, "status": "error", "error": "The check was lost when the runner restarted."}
                        save_run(r)
            except Exception:
                pass
            time.sleep(4)

    def dispatcher():
        while True:
            try:
                dispatch_once(comfy)
            except Exception:
                pass
            time.sleep(2)

    threading.Thread(target=watcher, daemon=True).start()
    threading.Thread(target=dispatcher, daemon=True).start()
    import updates
    updates.watch(COMFY_DIR, note)                # once a day: is a node pack or model behind its source? (only looks)

    # Visitors through a tunnel (Cloudflare adds these headers) must log in; this PC and the home network need not.
    import hashlib, hmac, secrets
    pw_file = ROOT / ".director_password"
    if not pw_file.exists():
        abc = "abcdefghjkmnpqrstuvwxyz23456789"
        pw_file.write_text("-".join("".join(secrets.choice(abc) for _ in range(4)) for _ in range(4)), encoding="utf8")
    password = pw_file.read_text(encoding="utf8").strip()
    session = hashlib.sha256(b"director-session:" + password.encode()).hexdigest()
    fails = {}
    login_page = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,
initial-scale=1"><title>Director · log in</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#0f1014;color:#ececf1;font:15px/1.5 Inter,'Segoe UI',system-ui,sans-serif}form{width:min(340px,90vw);padding:28px;
border:1px solid #262830;border-radius:14px;background:#16171c}h1{margin:0 0 4px;font:600 22px 'Space Grotesk',sans-serif}
p{margin:0 0 16px;color:#a9abb6;font-size:13px}input{width:100%;box-sizing:border-box;height:46px;padding:0 12px;border-radius:10px;
border:1px solid #30323c;background:#0f1014;color:#ececf1;font:16px Consolas,monospace}button{margin-top:12px;width:100%;height:46px;
border:0;border-radius:10px;background:#ff5fa8;color:#1a0a12;font-weight:700;font-size:15px}.e{color:#ff8a95;margin-top:10px}</style>
</head><body><form method="post" action="/login"><h1>Director</h1><p>Enter the password shown on the PC.</p>
<label for="pw" style="position:absolute;left:-9999px">Password</label><input id="pw" name="pw" type="password"
autocomplete="current-password" autofocus required><button>Log in</button>{MSG}</form></body></html>"""

    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def remote(self):
            return any(self.headers.get(h) for h in ("Cf-Connecting-IP", "Cf-Ray", "X-Forwarded-For"))

        def who(self):
            """The name the page sends (each device picks one); '' from old pages and the command line."""
            n = self.claimed()
            if n and privacy.locked(n) and not privacy.key_ok(n, self.headers.get("X-Director-Key") or self.cookie("dkey")):
                return ""                              # a name with a passcode, claimed without it: nobody
            return n

        def cookie(self, name):
            m = re.search(rf"(?:^|;\s*){name}=([^;]*)", self.headers.get("Cookie", ""))
            return urllib.parse.unquote(m.group(1)) if m else ""

        def claimed(self):
            """The name the page sends with its requests; pictures and videos the browser loads by itself (an <img>,
            a download) carry no such header, so the page also keeps it in a cookie."""
            return clean_name(urllib.parse.unquote(self.headers.get("X-Director-Who") or "") or self.cookie("dwho"))

        def see_run(self, rid):
            if not privacy.can_see_run(rid, self.who()):
                raise ValueError("That is not yours to open")
            return rid

        def see_paths(self, data):
            """Every file the page names in a request that renders, writes or looks at pictures must be one this
            person may open: anything in the request that reads as a path (uploads/..., runs/..., or a full path) is
            checked, wherever it sits. Without this a request could name someone else's picture, or any file on
            the PC, and have it rendered or described."""
            me = self.who()

            def is_file(v):
                try:
                    return (ROOT / v).exists()
                except (OSError, ValueError):
                    return False

            def walk(v, named=False):
                if isinstance(v, dict):
                    for k, x in v.items():                   # a "path", "base" or "donor" is a file whatever it looks like
                        walk(x, named or k in ("path", "base", "donor", "steps"))
                elif isinstance(v, list):
                    for x in v:
                        walk(x, named)
                elif isinstance(v, str) and v and (named or len(v) < 600 and "\n" not in v):
                    s = v.replace("\\", "/")
                    if not (named or re.match(r"(?i)(uploads|runs)/", s)   # words may start with "/" or "C:"; a path
                            or (pathlib.PurePath(v).is_absolute() or s.startswith(("/", "../", "./")))  # is on the PC
                            and (re.search(r"\.\w{2,5}$", s) or is_file(v))):                           # or ends in .ext
                        return
                    p = (ROOT / v).resolve()
                    inside = any(p.is_relative_to(d.resolve()) for d in (RUNS, UPLOADS))
                    if inside:
                        p = live_path(p).resolve()
                    if not inside or not privacy.can_see(p, me):
                        raise ValueError("One of the files named there is not yours to use, or is gone. Choose it again.")
            walk(data)
            return data

        def authed(self):
            if not self.remote():
                return True
            m = re.search(r"(?:^|;\s*)director=([0-9a-f]{64})", self.headers.get("Cookie", ""))
            return bool(m and hmac.compare_digest(m.group(1), session))

        def gate(self, u, body=b""):
            """Handle /login and refuse unauthenticated tunnel visitors. Returns True when the request is answered."""
            ip = self.headers.get("Cf-Connecting-IP") or self.client_address[0]
            if u.path == "/login" and self.command == "POST":
                recent = [t for t in fails.get(ip, []) if time.time() - t < 3600]
                pw = dict(urllib.parse.parse_qsl(body.decode("utf8", "replace"))).get("pw", "").strip()
                if len(recent) < 20 and hmac.compare_digest(pw.encode(), password.encode()):
                    fails.pop(ip, None)
                    self.send_response(303)
                    self.send_header("Location", "/")
                    self.send_header("Set-Cookie", f"director={session}; Max-Age=2592000; Path=/; HttpOnly; Secure; SameSite=Lax")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return True
                fails[ip] = recent + [time.time()]
                time.sleep(1.5)
                msg = "Too many tries; wait an hour." if len(recent) >= 20 else "That's not it."
                self.send(401, login_page.replace('{MSG}', f'<div class="e">{msg}</div>').encode(), "text/html; charset=utf-8")
                return True
            if self.authed():
                return False
            if u.path.startswith("/api/"):
                self.send(401, {"error": "log in first"})
            else:
                self.send(200, login_page.replace("{MSG}", "").encode(), "text/html; charset=utf-8")
            return True

        def send(self, code, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            if code >= 400 and self.path.startswith("/api/"):
                note(f"{code}  {self.command} {self.path[:200]}  {self.who() or '-'}{' (tunnel)' if self.remote() else ''}  "
                     f"{body[:300].decode('utf8', 'replace')}")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            # Pictures and videos are asked for by the browser itself, without the page's name header: every answer to
            # the page hands the browser the name (and passcode key) as cookies, so those requests carry them too.
            for head, name in (("X-Director-Who", "dwho"), ("X-Director-Key", "dkey")):
                val = self.headers.get(head)
                if val is not None and urllib.parse.unquote(val) != self.cookie(name):
                    self.send_header("Set-Cookie", f"{name}={urllib.parse.quote(urllib.parse.unquote(val))}; "
                                                   f"Max-Age=31536000; Path=/; SameSite=Lax")
            self.end_headers()
            self.wfile.write(body)

        def send_file(self, p, download=False):
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if not (ctype.split("/")[0] in ("image", "video", "audio") and "svg" not in ctype
                    or ctype in ("application/json", "application/zip", "text/plain")):
                ctype, download = "application/octet-stream", True   # never a page or a script from this address
            size = p.stat().st_size
            disp = ""
            if download:
                ascii_name = re.sub(r"[^\w .-]+", "_", p.name)
                disp = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(p.name)}"
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            if rng and (m := re.match(r"bytes=(\d*)-(\d*)", rng)):
                start = int(m.group(1) or 0)
                end = int(m.group(2)) if m.group(2) else size - 1
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("X-Content-Type-Options", "nosniff")        # the type above, whatever the bytes look like
            self.send_header("Content-Security-Policy", "sandbox")       # opened on its own, a file runs no script
            if disp:
                self.send_header("Content-Disposition", disp)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if self.gate(u):
                return
            try:
                if u.path == "/":
                    return self.send(200, (ROOT / "comfy_runner_ui.html").read_bytes(), "text/html; charset=utf-8")
                if u.path == "/api/workflows":
                    return self.send(200, list_workflows())
                if u.path == "/api/director/status":
                    st = director.gpu_status(comfy)
                    v = queue_view()
                    st["queue"] = {"waiting": len(v["items"]), "people": v["people"], "free_in": v["free_in"]}
                    st["accel"] = {"on": director.accel_on(), "installed": director.ACCEL_NODE.is_file(),
                                   "can_set": not self.remote() or is_reviewer(self.who())}
                    st["writers"] = director.writers_view() | {"can_set": st["accel"]["can_set"]}
                    if _q["lm_running"] and st["owner"] == "free":
                        st["owner"] = "handover"
                    return self.send(200, st)
                if u.path == "/api/director/draft":
                    if not self.who():                    # no name (or a name without its passcode): no draft
                        return self.send(200, {"draft": None, "history": [], "reviewer": False})
                    got = draft_get(q.get("id"), self.who(), old_too=not self.remote() and is_reviewer(self.who()))
                    if not q.get("id"):
                        got["reviewer"] = is_reviewer(self.who())
                    return self.send(200, got)
                if u.path == "/api/director/review":         # completed drafts waiting for the reviewer
                    if not is_reviewer(self.who()):
                        return self.send(200, {"drafts": [], "reviewer": False})
                    return self.send(200, {"drafts": to_review(), "reviewer": True})
                if u.path == "/api/director/published":      # published versions everyone can start from
                    if q.get("id"):
                        rec = published_get(q["id"])
                        return self.send(200 if rec else 404, rec or {"error": "No such published version"})
                    return self.send(200, {"published": published_list(include_archived=is_reviewer(self.who())),
                                           "reviewer": is_reviewer(self.who())})
                if u.path == "/api/assets":               # the asset library: role, labels, details seen per file
                    import assets
                    me = self.who()
                    return self.send(200, {"assets": {k: v for k, v in assets.load().items() if privacy.can_see(ROOT / k, me)}})
                if u.path == "/api/refs/state":           # the Reference Studio: families, what it made, the trash
                    me = self.who()
                    return self.send(200, {"library": refstudio.library([p for p in q.get("extra", "").split("|") if p],
                                                                        see=lambda f: privacy.can_see(f, me)),
                                           "made": refstudio.made(me) if me else [],
                                           "trash": refstudio.trash_list(me, unowned=is_reviewer(me)) if me else [],
                                           "views": {k: v[0] for k, v in refstudio.VIEWS.items()},
                                           "keep": refstudio.KEEP, "keep_default": refstudio.KEEP_DEFAULT,
                                           "step_pics": refstudio.STEP_PICS})
                if u.path == "/api/refs/sheet":           # one picture of everything a run made
                    return self.send_file(refstudio.sheet(self.see_run(q["id"])), download=q.get("dl") == "1")
                if u.path == "/api/refs/uses":          # only the runs this person may open, not everyone's
                    me = self.who()
                    ok = q.get("root") and privacy.can_see(ROOT / q["root"], me)
                    return self.send(200, {"uses": [x for x in refstudio.uses(q["root"])
                                                    if privacy.can_see_run(x["id"], me)] if ok else []})
                if u.path == "/api/people":
                    names = people_names()
                    return self.send(200, {"people": names, "you": self.who(), "locked": privacy.locked_names(names),
                                           "need_key": bool(self.claimed()) and not self.who()})
                if u.path == "/api/job":
                    return self.send(200, job_view(q.get("id", "")))
                if u.path == "/api/updates":             # what the daily check found (node packs, models)
                    import updates
                    return self.send(200, updates.view() | {"can_check": not self.remote() or is_reviewer(self.who()),
                                                            "checking": updates._lock.locked(),
                                                            "working": updates._job_lock.locked()})
                if u.path == "/api/source":              # what a take / film clip was made from, plus its plain prompt
                    src = source_of(self.see_run(q["id"]), q.get("clip") or None)
                    return self.send(200, {k: src[k] for k in ("title", "film", "clip", "sections", "seconds", "seed", "size", "refs")}
                                     | {"run": src["run"]["id"], "video": src["video"] and str(src["video"].relative_to(ROOT)).replace("\\", "/"),
                                        "plain": director.plain_prompt(src["sections"], abs_refs(src["refs"]), src["seconds"])})
                if u.path == "/api/fidelity/log":
                    import fidelity
                    return self.send(200, fidelity.log_summary())
                if u.path == "/api/package":
                    return self.send_file(make_package(self.see_run(q["id"])), download=True)
                if u.path == "/api/fields":
                    g = load_graph(find_workflow(q.get("wf"), paths=False))
                    return self.send(200, fields(g))
                if u.path == "/api/runs":
                    try:
                        st = comfy.json("/queue")
                        comfy_state = {"up": True, "running": len(st["queue_running"]), "pending": len(st["queue_pending"])}
                    except Exception:
                        comfy_state = {"up": False}
                    me, limit = self.who(), int(q.get("limit", 40))       # only your own, and what was published
                    runs, projects = runs_for(me, limit, q.get("open", "").split(","), not self.remote(),
                                              lambda r: privacy.can_see_run(r["id"], me))
                    for r in runs:                 # a film's clips (with their fidelity), even if they are older
                        if r.get("kind") == "film":
                            r["_parts"] = []
                            for pid in r.get("parts", []):
                                try:
                                    p = read_run(pid)
                                    r["_parts"].append({k: p.get(k) for k in ("id", "workflow", "status", "outputs", "clip", "fidelity", "error")})
                                except Exception:
                                    r["_parts"].append({"id": pid, "status": "error"})
                            if (r.get("fidelity") or {}).get("status") == "done":
                                r["fidelity"].update(film_fidelity(r))
                    for r in runs:                   # a fix round already started: the page shows it, not the button
                        r["_fixing"] = fix_under_way(r["id"], runs)
                    roots = {r["id"]: r for r in runs if r.get("iterate")}
                    for r in runs:                   # each version of an iteration shows the iteration's state
                        root_id = r["id"] if r.get("iterate") else r.get("iteration")
                        if root_id:
                            if root_id not in roots:
                                try:
                                    roots[root_id] = read_run(root_id)
                                except Exception:
                                    continue
                            r["_iter"] = {**roots[root_id].get("iterate", {}), "root": root_id}
                        if r.get("kind") == "film" and r.get("status") not in ("error", "cancelled"):
                            r["_newer"] = newest_version(r["id"], runs) != r["id"]
                    return self.send(200, {"runs": runs, "comfy": comfy_state,
                                           "queue": queue_view(self.who()), "you": self.who(),
                                           "admin": not self.remote(),
                                           "projects": projects,
                                           "chain": {"lengths": director.CHAIN_LENGTHS, "head": director.CHAIN_HEAD,
                                                     "drop": director.CHAIN_DROP, "fps": director.FPS}})
                if u.path == "/api/styles":             # the style and genre picker
                    return self.send(200, styles.catalogue())
                if u.path == "/api/file":               # a file inside runs/ or uploads/ only
                    p = (ROOT / q["path"]).resolve()
                    if any(p.is_relative_to(d.resolve()) for d in (RUNS, UPLOADS)):
                        p = live_path(p).resolve()       # a deleted still that is a reference: from the trash
                    if (not any(p.is_relative_to(d.resolve()) for d in (RUNS, UPLOADS)) or not p.is_file()
                            or not privacy.can_see(p, self.who())):       # someone else's: as if it were not there
                        return self.send(404, {"error": "not found"})
                    return self.send_file(p, download=q.get("dl") == "1")
                if u.path == "/api/view":                # the picture a saved workflow starts with (ComfyUI's input folder)
                    name, sub = q.get("filename", ""), q.get("subfolder", "")
                    if (f"{sub}/{name}" if sub else name) not in workflow_pictures():
                        return self.send(404, {"error": "not found"})   # not everyone's uploads and renders by name
                    qs = urllib.parse.urlencode({"filename": name, "type": "input", "subfolder": sub})
                    return self.send(200, comfy.req(f"/view?{qs}"), "image/png")
                return self.send(404, {"error": "not found"})
            except Exception as e:
                if isinstance(e, (ConnectionError, TimeoutError)):       # the phone left mid-video: nobody to answer
                    self.close_connection = True
                    return
                return self.send(400, {"error": tell(e)})

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            n = int(self.headers.get("Content-Length", 0))
            if u.path == "/login" or not self.authed():       # never read a big body from someone not logged in
                if self.gate(u, self.rfile.read(min(n, 4096))):
                    self.close_connection = True
                    return
            body = self.rfile.read(n)
            try:
                if u.path == "/api/upload":              # raw file body; ?name=photo.jpg
                    name = re.sub(r"[^\w.\- ]", "_", pathlib.Path(q.get("name", "upload.bin")).name)[:120]
                    if len(body) < n or not body:        # a phone on a weak signal: the connection ended mid-file
                        raise ValueError(f"Only {len(body) // 1024} KB of {n // 1024} KB of {name} arrived. Try again.")
                    dst, again = keep_upload(body, name, self.who())   # the same file again: reused, with what is known about it
                    note(f"upload  {name}  {len(body) // 1024} KB  {self.who() or '-'}{' (tunnel)' if self.remote() else ''}  "
                         f"{'already here as' if again else 'saved as'} {dst.name}  kind={director.kind_of(dst) or 'unknown'}")
                    return self.send(200, {"path": str(dst.relative_to(ROOT)).replace("\\", "/"),
                                           "kind": director.kind_of(dst), "name": name})
                data = json.loads(body or b"{}")
                if u.path == "/api/people/unlock":           # the passcode of a name, once per device
                    ip = self.headers.get("Cf-Connecting-IP") or self.client_address[0]
                    recent = [t for t in fails.get(ip, []) if time.time() - t < 3600]
                    key = privacy.check(data.get("name", ""), data.get("pin", "")) if len(recent) < 20 else ""
                    if not key:
                        fails[ip] = recent + [time.time()]
                        time.sleep(1.5)
                        note(f"passcode refused for {clean_name(data.get('name', ''))} from {ip}")
                        return self.send(403, {"error": "Too many tries; wait an hour." if len(recent) >= 20 else "That is not the passcode."})
                    return self.send(200, {"key": key})
                if u.path == "/api/people/lock":             # set, change or remove your own passcode
                    if not self.who():
                        raise ValueError("Pick your name first" if not self.claimed() else "Type your current passcode first")
                    key = privacy.set_pin(self.who(), data.get("pin", ""))
                    note(f"passcode {'set' if key else 'removed'} for {self.who()}")
                    return self.send(200, {"key": key})
                if u.path == "/api/director/example":       # the packaged example, as this person's own pictures and plan
                    if not self.who():
                        raise ValueError("Pick your name first" if not self.claimed() else "Type your passcode first")
                    got = load_example(data.get("name", ""), self.who())
                    note(f"example  {got['title']}  for {self.who()}")
                    return self.send(200, got)
                if u.path == "/api/director/link":
                    dst = director.fetch_url(data["url"], local_ok=not self.remote())
                    if refstudio.assets.key(dst) not in refstudio.assets.load():      # this person's, like an upload
                        refstudio.assets.update(dst, owner=self.who(), kind=director.kind_of(dst))
                    return self.send(200, {"path": str(dst.relative_to(ROOT)).replace("\\", "/"),
                                           "kind": director.kind_of(dst), "name": dst.name.split("_", 2)[-1]})
                if u.path == "/api/director/pick":          # one clip's references, from the labels (no language model)
                    page = data.get("refs") or []
                    lib = director.tag_refs(abs_refs(page), limit=False)
                    keys = [director.path_key(x) for x in director.pick_refs(lib, data.get("clip") or {}, data.get("shared"))]
                    return self.send(200, {"refs": [r["path"] for r in page if director.path_key(abs_refs([r])[0]["path"]) in keys]})
                if u.path in ("/api/director/still", "/api/director/write", "/api/director/plan", "/api/director/still/write",
                              "/api/director/label", "/api/director/film", "/api/director/render", "/api/director/retake",
                              "/api/director/film/redo", "/api/refs/make"):
                    self.see_paths(data)                     # only this person's own pictures, videos and sounds
                if u.path == "/api/director/still":         # Qwen-Image 2.1 stills, through the shared queue
                    if data.get("preview"):                  # only the prompt it would use, for the page to show
                        prompt, used = still_source(data)
                        return self.send(200, {"prompt": prompt, "pictures": len(used), "tags": [r["tag"] for r in used]})
                    if data.get("from") not in ("clip", "shot") and not data.get("anyway"):
                        # (no "import director" here: inside this method it would hide the module for every route)
                        story = director.still_story(data.get("prompt", ""))
                        if story:                            # a story draws characters twice: ask before spending GPU
                            return self.send(200, {"story": story, "runs": []})
                    runs = start_still(comfy, data, cache, self.who())
                    return self.send(200, {"runs": [r["id"] for r in runs], "prompt": runs[0]["still"]["prompt"],
                                           "queue": queue_view(self.who())})
                if u.path in ("/api/director/write", "/api/director/plan", "/api/director/still/write", "/api/director/label"):
                    kind = ("still" if u.path.endswith("still/write") else "label" if u.path.endswith("label")
                            else "write" if u.path.endswith("write") else "plan")
                    jid = add_lm_job(kind, data, self.who())        # waits its turn; the page polls /api/job
                    return self.send(200, job_view(jid))
                if u.path == "/api/director/fix":          # a fixed prompt (here or for another tool), via the queue
                    src = source_of(self.see_run(data["id"]), data.get("clip") or None)
                    target = "h3" if data.get("target") == "h3" else "other"
                    payload = {"target": target, "sections": src["sections"], "refs": src["refs"], "notes": data.get("notes", ""),
                               "title": src["title"],
                               **({k: src["style"][k] for k in ("style", "genre", "strength")} if src.get("style") else {}),
                               "seconds": src["seconds"], "frames": result_frames(src),
                               "plain": director.plain_prompt(src["sections"], abs_refs(src["refs"]), src["seconds"])}
                    return self.send(200, job_view(add_lm_job("fix", payload, self.who())))
                if u.path == "/api/director/film/redo":     # one clip again -> a new version of the film
                    runs = load_runs(400)
                    me = self.who()                          # on top of every fix since, of the versions this person may open
                    base = self.see_run(newest_version(self.see_run(data["film"]),
                                                       [r for r in runs if privacy.can_see_run(r["id"], me)]))
                    if iterate.running_on(base, runs):
                        return self.send(409, {"error": "This film is iterating: stop it first, or let it finish."})
                    f = redo_film_clip(comfy, base, data["clip"], data.get("sections", {}), cache, self.who(),
                                       bool(data.get("new_seed")))
                    on = read_run(base)
                    return self.send(200, {"film": f["id"], "queue": queue_view(self.who()),
                                           "remade_after": f.get("remade_after") or [],
                                           "built_on": on.get("workflow") if base != data["film"] else None})
                if u.path == "/api/director/retake":        # a single take again with changed sections
                    rec = read_run(self.see_run(data["id"]))
                    d = {**rec["director"], "takes": 1,
                         "sections": {**rec["director"].get("sections", {}), **data.get("sections", {})},
                         "seed": "random" if data.get("new_seed") else rec["values"].get("seed"),
                         "name": (rec["director"].get("name") or "clip") + " fix"}
                    runs = start_director_run(comfy, d, cache, self.who())
                    return self.send(200, {"runs": [r["id"] for r in runs], "queue": queue_view(self.who())})
                if u.path in ("/api/iterate/start", "/api/iterate/stop"):     # fix rounds until clean (iterate.py)
                    rec = read_run(data["id"])
                    if self.remote() and rec.get("owner") and name_key(rec["owner"]) != name_key(self.who()):
                        return self.send(403, {"error": f"Only {rec['owner']} (or someone at the PC) can do this."})
                    if u.path.endswith("stop"):
                        return self.send(200, {"iterate": iterate.stop(rec["id"])["iterate"]})
                    rec = iterate.start(rec["id"], self.who() or rec.get("owner", ""),
                                        data.get("rounds", iterate.MAX_ROUNDS), data.get("budget", iterate.BUDGET_MIN))
                    iterate.tick([rec])                     # checked already: the first round is queued now
                    return self.send(200, {"iterate": rec["iterate"], "queue": queue_view(self.who())})
                if u.path.startswith("/api/fidelity/"):
                    import fidelity
                    rec = read_run(data["id"])
                    if self.remote() and rec.get("owner") and name_key(rec["owner"]) != name_key(self.who()):
                        return self.send(403, {"error": f"Only {rec['owner']} (or someone at the PC) can do this."})
                    if u.path == "/api/fidelity/check":          # run the monitor (again)
                        return self.send(200, job_view(queue_monitor(rec, again=bool(data.get("again")))))
                    if u.path == "/api/fidelity/fix":            # the one automatic fix round
                        if fix_under_way(rec["id"]):
                            return self.send(409, {"error": "The fix round for this has already started: "
                                                            "its new version is in the queue or in Results."})
                        n = len(rec.get("parts", [])) or 1
                        return self.send(200, job_view(add_lm_job("autofix", {"id": rec["id"]}, self.who(), est=0.6 + 0.4 * n)))
                    if u.path == "/api/fidelity/mark":           # the owner's call on one check
                        status = data["status"]
                        if status not in ("agreed", "dismissed", "ok", "wrong", "open", "ask"):
                            return self.send(400, {"error": "unknown status"})
                        part = data.get("run") or rec["id"]      # the run itself, or one clip of this film: no other run
                        if part != rec["id"] and part not in (rec.get("parts") or []):
                            return self.send(403, {"error": "That clip is not part of this film."})
                        target = read_run(part)
                        f = target.get("fidelity") or {}
                        lists = [f.get("checks", []), f.get("owner", []), f.get("rules", []), f.get("film_rules", [])] \
                            + list((f.get("continuity") or {}).values())
                        hit = next((c for lst in lists for c in lst if c.get("id") == data["check"]), None)
                        if not hit:
                            return self.send(404, {"error": "no such check"})
                        hit["status"] = status
                        if data.get("note") is not None:
                            hit["note"] = str(data["note"])[:500]
                        if "checks" in f or "rules" in f:
                            target["fidelity"] = {**fidelity.finish(f), "status": f.get("status", "done")}
                        save_run(target)
                        fidelity.log("mark", run=target["id"], check=data["check"], kind=hit.get("kind"), status=status,
                                     monitor_said=hit.get("verdict"))
                        rec = read_run(rec["id"])
                        rec.pop("approved", None)
                        save_run(rec)
                        return self.send(200, {"ok": True})
                    if u.path == "/api/fidelity/note":           # a problem the owner saw: a finding they agree with
                        if iterate.running_on(rec["id"]):
                            return self.send(409, {"error": "It is iterating: stop it first, or add the note to the version it makes"})
                        try:
                            return self.send(200, {"item": add_note(rec["id"], data.get("clip"), data.get("text"), self.who(),
                                                                   liked=bool(data.get("liked")))})
                        except ValueError as e:
                            return self.send(400, {"error": str(e)})
                    if u.path == "/api/fidelity/approve":        # like tagging a milestone
                        why, left = approval_blockers(rec)
                        if rec.get("status") != "done":
                            return self.send(409, {"error": "It isn't finished yet", "why": why})
                        if why and not data.get("force"):
                            return self.send(409, {"error": "Not yet: " + "; ".join(why), "why": why, "left": len(left)})
                        rec["approved"] = {"at": time.time(), "by": self.who(), "forced": bool(why), "left": len(left),
                                           "why": why}
                        save_run(rec)
                        fidelity.log("approve", run=rec["id"], forced=bool(why), left=len(left), why=why)
                        return self.send(200, {"ok": True})
                    return self.send(404, {"error": "not found"})
                if u.path == "/api/job/cancel":
                    j = JOBS.get(data.get("id", ""))
                    if j and j["status"] == "waiting" and (not self.remote() or name_key(j["owner"]) == name_key(self.who())):
                        j.update(status="cancelled", finished=time.time())
                    return self.send(200, {"ok": True})
                if u.path == "/api/director/draft":
                    me, at_pc = self.who(), not self.remote()
                    if not data.get("why"):               # what the draft may share with its owner, before it is saved
                        privacy.keep_seen(privacy.draft_saved(data["draft"], me), me)
                    updated = draft_put(data["draft"], data.get("why", ""), me, fresh=bool(data.get("fresh")))
                    try:                                  # what the draft says about its own files goes to the library too
                        import assets
                        assets.remember([r for r in (data["draft"] or {}).get("refs") or []
                                         if r.get("path") and privacy.may_change(refstudio._abs(r["path"]), me, at_pc)], me)
                    except Exception as e:                # the draft is saved either way
                        print(f"asset library: {e}")
                    return self.send(200, {"updated": updated})
                if u.path == "/api/updates/check":            # look again now (in the background; the page asks how it went)
                    import updates
                    if self.remote() and not is_reviewer(self.who()):
                        return self.send(403, {"error": "Only someone at the PC can do this."})
                    if not updates._lock.locked():
                        threading.Thread(target=updates.check, args=(COMFY_DIR,), daemon=True).start()
                    return self.send(200, {"checking": True})
                if u.path in ("/api/updates/apply", "/api/updates/rollback", "/api/updates/snooze", "/api/updates/drop_old"):
                    import updates
                    if self.remote() and not is_reviewer(self.who()):
                        return self.send(403, {"error": "Only someone at the PC can do this."})
                    name, act = str(data.get("name", "")), u.path.rsplit("/", 1)[-1]
                    note(f"updates  {act} {name}  by {self.who() or 'the PC'}")
                    if act == "snooze":
                        updates.snooze(name, max(0, min(90, int(data.get("days", 7)))))
                    elif act == "drop_old":
                        updates.drop_old(name, COMFY_DIR)
                    else:                                 # in the background: update -> restart -> tests -> keep or go back
                        updates.start("update" if act == "apply" else "rollback", name, COMFY_DIR, UpdateHooks(comfy), note)
                    return self.send(200, updates.view())
                if u.path == "/api/director/settings":        # the PC's own settings: changed at the PC or by the reviewer
                    if self.remote() and not is_reviewer(self.who()):
                        return self.send(403, {"error": "Only someone at the PC can change this."})
                    if "accel" in data:
                        director.set_setting("accel", bool(data.get("accel")))
                        note(f"setting  accel={bool(data.get('accel'))}  by {self.who() or 'the PC'}")
                    if isinstance(data.get("writers"), dict):  # which language model does which kind of work
                        director.set_writers(data["writers"])
                        note(f"setting  writers={json.dumps(data['writers'])}  by {self.who() or 'the PC'}")
                    return self.send(200, {"accel": director.accel_on(), "writers": director.writers_view()})
                if u.path == "/api/director/project":         # close the open project, or reopen a past one
                    if data.get("action") == "reopen":
                        return self.send(200, project_reopen(self.who(), data.get("id", "")))
                    return self.send(200, {"project": project_close(self.who(), data.get("name", ""))})
                if u.path == "/api/director/stage":           # complete, accept, send back, publish, reopen, hold
                    return self.send(200, draft_stage(data.get("action", ""), self.who(), data.get("of", ""),
                                                      data.get("note", "")))
                if u.path == "/api/director/archive":         # the reviewer retires (or restores) a published version
                    return self.send(200, published_archive(data.get("id", ""), self.who(), data.get("archive", True)))
                if u.path == "/api/director/film":
                    track = (data.get("soundtrack") or {}).get("path")
                    if track:                              # one of this person's own uploaded sound or video files
                        tp = (ROOT / track).resolve()
                        if (UPLOADS.resolve() not in tp.parents or not tp.is_file()
                                or director.kind_of(tp) not in ("audio", "video") or not privacy.can_see(tp, self.who())):
                            raise ValueError("The soundtrack has to be a sound or video file you uploaded. Choose it again.")
                    return self.send(200, {"film": start_film(comfy, data, cache, self.who())["id"],
                                           "queue": queue_view(self.who())})
                if u.path == "/api/director/render":
                    runs = start_director_run(comfy, data, cache, self.who())
                    return self.send(200, {"runs": [r["id"] for r in runs], "queue": queue_view(self.who())})
                if u.path == "/api/run":
                    wf, vals = page_values(data.get("wf"), data.get("values"), self.who())
                    runs = start_run(comfy, wf, vals, max(1, min(int(data.get("count", 1)), 20)), cache,
                                     owner=self.who() or "")
                    return self.send(200, {"runs": [r["id"] for r in runs]})
                if u.path.startswith("/api/refs/"):       # the Reference Studio (refstudio.py)
                    if u.path == "/api/refs/make":
                        out = refstudio.make(comfy, data, cache, self.who())
                        return self.send(200, {**out, "queue": queue_view(self.who())} if out["runs"] else out)
                    me, at_pc = self.who(), not self.remote()     # changing or deleting takes more than seeing it
                    many = u.path == "/api/refs/forget_many"      # that one leaves out what is not yours, and says so
                    for p in [data.get("path"), data.get("into"), *([] if many else data.get("roots") or [])]:
                        if p and not privacy.may_change(refstudio._abs(p), me, at_pc):
                            raise ValueError("That picture is not yours to change")
                    if u.path == "/api/refs/about":           # name, labels, a version's name
                        vals = {k: str(data[k])[:200] for k in ("role", "labels", "vname") if k in data}
                        if "group" in data:
                            vals["group"] = data["group"] if data["group"] in refstudio.GROUPS else None
                        return self.send(200, refstudio.assets.update(refstudio._abs(data["path"]), self.who(), kind="image", **vals))
                    if u.path == "/api/refs/combine":
                        return self.send(200, refstudio.combine(data["into"], data.get("roots") or [], self.who()))
                    if u.path == "/api/refs/forget_many":     # whole references, picked in the list
                        return self.send(200, refstudio.forget_many(data.get("roots") or [], me,
                                                                    lambda f: privacy.may_change(f, me, at_pc)))
                    if u.path == "/api/refs/forget":
                        return self.send(200, refstudio.forget(data["path"], self.who()))
                    if u.path in ("/api/refs/keep", "/api/refs/restore"):
                        if u.path.endswith("keep"):
                            rec = read_run(pathlib.Path(data["id"]).name)
                        else:
                            t = RUNS / TRASH / pathlib.Path(data["trash"]).name
                            rec = json.loads((t / json.loads((t / "deleted.json").read_text(encoding="utf8"))["id"]
                                              / "run.json").read_text(encoding="utf8"))
                        if self.remote() and name_key(rec.get("owner") or "") != name_key(self.who()):
                            return self.send(403, {"error": f"Only {rec.get('owner') or 'someone at the PC'} can do this."})
                        if u.path.endswith("keep"):
                            return self.send(200, refstudio.keep(rec["id"], data.get("mode", "version"), self.who(), data.get("file", "")))
                        return self.send(200, refstudio.restore(data["trash"]))
                    return self.send(404, {"error": "not found"})
                if u.path == "/api/delete":              # into runs/_trash; the owner or someone at the PC
                    rec = read_run(pathlib.Path(data["id"]).name)
                    if self.remote() and rec.get("owner") and name_key(rec["owner"]) != name_key(self.who()):
                        return self.send(403, {"error": f"Only {rec['owner']} (or someone at the PC) can delete this."})
                    if self.remote() and not rec.get("owner"):
                        return self.send(403, {"error": "Runs from before names can only be deleted at the PC."})
                    return self.send(200, delete_run(rec["id"]))
                if u.path == "/api/cancel":
                    rec = json.loads((RUNS / pathlib.Path(data["id"]).name / "run.json").read_text(encoding="utf8"))
                    if self.remote() and rec.get("owner") and name_key(rec["owner"]) != name_key(self.who()):
                        return self.send(403, {"error": f"Only {rec['owner']} (or someone at the PC) can cancel this."})
                    todo = [rec]
                    if rec.get("kind") == "film":
                        todo = [json.loads((RUNS / p / "run.json").read_text(encoding="utf8")) for p in rec["parts"]]
                    for r in todo:
                        with _q_lock:                    # not while the dispatcher is sending it
                            r = json.loads((RUNS / r["id"] / "run.json").read_text(encoding="utf8"))
                            if r["status"] == "waiting":
                                r["status"] = "cancelled"
                                save_run(r)
                                continue
                        if r["status"] not in ("queued", "running"):
                            continue
                        try:                             # ComfyUI answers these with an empty body, and may be down
                            comfy.req("/queue", json.dumps({"delete": [r["prompt_id"]]}).encode(),
                                      {"Content-Type": "application/json"})
                            if r["status"] == "running":
                                comfy.req("/interrupt", b"{}", {"Content-Type": "application/json"})
                        except OSError as e:
                            note(f"cancel  {r['id']}  ComfyUI did not answer: {e}")
                        r["status"] = "cancelled"
                        save_run(r)
                    if rec.get("kind") == "film":
                        rec["status"] = "cancelled"
                        save_run(rec)
                    return self.send(200, {"ok": True})
                return self.send(404, {"error": "not found"})
            except Exception as e:
                return self.send(400, {"error": tell(e)})

    try:                                                  # the asset library, from every draft and run so far
        import assets
        if not assets.LIBRARY.exists():
            print(f"  asset library: {assets.backfill()} files described, from saved drafts and runs")
    except Exception as e:
        print(f"  asset library: could not build it ({e})")
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    srv = QuietServer((host, a.port), H)
    note(f"start  port {a.port}")
    print(f"  log: {LOG}")
    print(f"Workflow runner at http://127.0.0.1:{a.port}  (ComfyUI: {a.server})")
    if a.lan:
        print("  --lan: also reachable from other devices on your network, with no password. Stop it when done.")
    print("  Ctrl+C to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://127.0.0.1:8188", help="ComfyUI address")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="workflows that can be run")
    p = sub.add_parser("inspect", help="show what can be changed in a workflow")
    p.add_argument("workflow")
    p = sub.add_parser("run", help="run a workflow with changes")
    p.add_argument("workflow")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--count", type=int, default=1, help="runs to queue, each with a new random seed")
    p.add_argument("--no-wait", action="store_true", help="queue and return without waiting for results")
    p = sub.add_parser("ui", help="start the web page")
    p.add_argument("--port", type=int, default=8190)
    p.add_argument("--lan", action="store_true", help="also allow phones/PCs on your network (no password)")
    a = ap.parse_args()
    RUNS.mkdir(exist_ok=True)
    try:
        {"list": cmd_list, "inspect": cmd_inspect, "run": cmd_run, "ui": cmd_ui}[a.cmd](a)
    except (FileNotFoundError, ValueError, KeyError, RuntimeError) as e:
        sys.exit(str(e).strip('"'))


if __name__ == "__main__":
    main()
