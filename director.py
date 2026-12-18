"""Director pipeline for the web page: references (files or links) + an idea -> an H3 prompt written by a local
LM Studio model -> a MiniMax H3 graph with exactly those references -> ComfyUI. One GPU: LM Studio and ComfyUI
take turns (ComfyUI's models are freed before the language model loads; the language model is unloaded before
anything renders).

Used by comfy_runner.py (web page endpoints under /api/director/...). Standard library only, plus Pillow if
available (to shrink pictures before the language model sees them).
"""
import base64
import copy
import io
import json
import mimetypes
import os
import pathlib
import random
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
UPLOADS = ROOT / "uploads"
BASE_GRAPH = ROOT / "workflows" / "api_biscuit_base.json"
LMS = pathlib.Path.home() / ".lmstudio" / "bin" / "lms.exe"
LM_URL = "http://127.0.0.1:1234"
LM_MODEL = "google/gemma-4-e4b"
FPS = 24
N_R2V, N_REFS, N_IDE, N_VIDEO, N_NOISE, N_SAVE, N_PIC = "110", "2030", "2031", "2032", "418", "133", "2010"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}
AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"}
LIMITS = {"image": 9, "video": 3, "audio": 3}
TAG = {"image": "Picture", "video": "Video", "audio": "Audio"}
SECTIONS = [("subjects", "subject_definitions"), ("summary", "summary"), ("keep", "retention_analysis"),
            ("shot", "detailed_description"), ("sound", "overall_soundscape"), ("music", "non_diegetic_music")]

# What the GPU is doing, as far as this server knows (shown in the page's GPU pill).
phase = {"state": "", "detail": "", "since": 0.0}
_gpu_lock = threading.Lock()


def set_phase(state, detail=""):
    phase.update(state=state, detail=detail, since=time.time())


def kind_of(path):
    ext = pathlib.Path(path).suffix.lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "audio" if ext in AUDIO_EXT else ""


def safe_name(name):
    return re.sub(r"[^\w.\- ]", "_", pathlib.Path(name).name)[:120] or "file"


# ---------------------------------------------------------------- links
def _public_link(url):
    """Refuse a link that is not on the public internet: this PC, the home network, link-local. Otherwise a visitor
    could have the Director fetch from services only this PC can reach (ComfyUI, LM Studio, a router)."""
    import ipaddress
    import socket
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Only http(s) links to a picture, video or sound file")
    try:
        found = {a[4][0] for a in socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80))}
    except OSError:
        raise ValueError("That link's site could not be found")
    if not found or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise ValueError("That link points inside this network, not at the internet. Upload the file instead.")


def _public_connection(address, *args, **kwargs):
    """Connect, then refuse unless the address really connected to is on the public internet. The name was looked up
    once for _public_link and is looked up again here: a site can answer the two differently (DNS rebinding), so
    only this check, made before anything is sent, counts."""
    import ipaddress
    import socket
    sock = socket.create_connection(address, *args, **kwargs)
    try:
        ip = ipaddress.ip_address(sock.getpeername()[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global:
            raise ValueError("That link points inside this network, not at the internet. Upload the file instead.")
    except Exception:
        sock.close()
        raise
    return sock


def _public_handlers():
    import http.client

    class Http(http.client.HTTPConnection):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._create_connection = _public_connection

    class Https(http.client.HTTPSConnection):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._create_connection = _public_connection

    class HttpHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(Http, req)

    class HttpsHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(Https, req, context=getattr(self, "_context", None))

    return [HttpHandler, HttpsHandler, _PublicOnly, urllib.request.ProxyHandler({})]   # and never through a proxy


class _PublicOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _public_link(newurl)                             # a public link must not hand over to a private address
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_url(url, max_mb=300, local_ok=False):
    """Download a direct link to a picture, video or sound into uploads/. Returns the saved path.
    local_ok: also from this PC and the home network (someone at the PC may; a visitor may not)."""
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("Only http(s) links to a picture, video or sound file")
    opener = urllib.request.build_opener() if local_ok else urllib.request.build_opener(*_public_handlers())
    if not local_ok:
        _public_link(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (local video director)"})
    with opener.open(req, timeout=60) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
        name = safe_name(pathlib.Path(u.path).name or "download")
        if not kind_of(name):
            ext = mimetypes.guess_extension(ctype) or ""
            name = (pathlib.Path(name).stem or "download") + {".jpe": ".jpg"}.get(ext, ext)
        if not kind_of(name):
            raise ValueError(f"That link is not a picture, video or sound file ({ctype or 'unknown type'}). "
                             "Pages like YouTube are not supported: link the file itself.")
        UPLOADS.mkdir(exist_ok=True)
        dst = UPLOADS / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
        size, limit = 0, max_mb * 1024 * 1024
        with open(dst, "wb") as f:
            while chunk := r.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    f.close()
                    dst.unlink(missing_ok=True)
                    raise ValueError(f"That file is bigger than {max_mb} MB")
                f.write(chunk)
    return dst


# ---------------------------------------------------------------- GPU hand-off
def lm_models():
    try:
        with urllib.request.urlopen(LM_URL + "/api/v0/models", timeout=3) as r:
            return json.loads(r.read())["data"]
    except Exception:
        return None


def lm_unload_all():
    if LMS.exists():
        subprocess.run([str(LMS), "unload", "--all"], capture_output=True, timeout=120)
    else:
        for m in lm_models() or []:
            if m.get("state") == "loaded":
                try:
                    urllib.request.urlopen(urllib.request.Request(
                        LM_URL + "/api/v0/models/unload", json.dumps({"model": m["id"]}).encode(),
                        {"Content-Type": "application/json"}), timeout=60)
                except Exception:
                    pass


def comfy_busy(comfy):
    q = comfy.json("/queue")
    return bool(q["queue_running"] or q["queue_pending"])


def comfy_free(comfy):
    comfy.req("/free", json.dumps({"unload_models": True, "free_memory": True}).encode(),
              {"Content-Type": "application/json"})


def gpu_status(comfy):
    """Who has the GPU, for the page's pill: free | lm | handover | video_loading | video | error."""
    lm = lm_models()
    lm_loaded = [m["id"] for m in (lm or []) if m.get("state") == "loaded"]
    try:
        q = comfy.json("/queue")
        comfy_up, running, pending = True, len(q["queue_running"]), len(q["queue_pending"])
    except Exception:
        comfy_up, running, pending = False, 0, 0
    if phase["state"] in ("lm_loading", "writing", "handover") and time.time() - phase["since"] < 600:
        owner, detail = ("handover" if phase["state"] == "handover" else "lm"), phase["detail"]
    elif running:
        owner, detail = "video", f"{pending} waiting" if pending else ""
    elif lm_loaded:
        owner, detail = "lm", ", ".join(lm_loaded) + " loaded"
    else:
        owner, detail = "free", ""
    return {"owner": owner, "detail": detail, "comfy": {"up": comfy_up, "running": running, "pending": pending},
            "lmstudio": {"up": lm is not None, "loaded": lm_loaded}}


# ---------------------------------------------------------------- writing the prompt
SYSTEM = """You write prompts for MiniMax H3, a video model that makes one ~6 second photorealistic shot from reference
pictures, videos and sounds. Every reference has a tag: <Picture N>, <Video N> or <Audio N>. Write in plain,
concrete English. Return ONLY JSON with this shape:
{"roles": {"<tag>": "short role, e.g. Rider's face / The bike / The place / Motion and camera / Her voice"},
 "labels": {"<tag>": "who or what it shows, the view (front / side / back / close-up / full body), e.g. Biscuit, side"},
 "subjects": "...", "summary": "...", "keep": "...", "shot": "...", "sound": "...", "music": "..."}
Rules for each part:
- subjects: one line per subject, "<Subject K> is <what it is>, whose appearance comes from <Picture N>." People,
  animals, vehicles and props are subjects; the LAST subject is always the setting ("<Subject K> is the setting:
  ..."), from a place picture if there is one. Describe each look in a few concrete words.
- summary: one sentence starting "[reference generation] One continuous shot with no cuts." then what happens.
- keep: one line per subject, "<Subject K> (appears throughout [Shot 1]): fully_preserved - keep ... exactly as in
  <Picture N>." (the setting: partially_preserved). For each video add "<Video N>: motion reference only - copy the
  movement, timing and camera movement, not the appearance of anyone in it." For each sound add
  "<Audio N>: sound reference - use this voice / music / sound."
- shot: start with "The target video is photorealistic, cinematic ..." then a new line "[Shot 1] ..." describing
  the action, the camera, and what stays still. Use <Subject K> tags, never names alone.
- sound: natural sounds of the shot, and any dialogue as: says: <d>[English] the words</d>.
- music: one line, an original instrumental unless the idea asks otherwise; or "None." if there should be none.
Keep roles the user already gave exactly as given, and give a short role for EVERY tag in "roles".
Outside "subjects", always call subjects <Subject 1>, <Subject 2>... never by name or description alone.
Example subjects: "<Subject 1> is a small brown dog with a red collar, whose appearance comes from <Picture 2>.\\n
<Subject 2> is the setting: a sunny beach boardwalk, from <Picture 3>."
Example shot: "The target video is photorealistic, cinematic, natural light.\\n[Shot 1] A fixed wide camera. <Subject 1> runs
along <Subject 2> from left to right, following the path and timing of <Video 1>.\""""


def _image_part(path):
    data = pathlib.Path(path).read_bytes()
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((640, 640))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        data, mime = buf.getvalue(), "image/jpeg"
    except Exception:
        mime = mimetypes.guess_type(str(path))[0] or "image/png"
        if len(data) > 4 * 1024 * 1024:
            return None
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


def tag_refs(refs, limit=True):
    """Give each reference its <Picture N>/<Video N>/<Audio N> tag in list order.
    limit=False: a film's whole reference library, which may hold more than one clip can take."""
    import assets
    counts = {"image": 0, "video": 0, "audio": 0}
    out = []
    for r in refs:
        r = assets.fill(r)               # role, labels and details seen the library knows, where the draft left them empty
        k = r["kind"]
        counts[k] += 1
        if limit and counts[k] > LIMITS[k]:
            raise ValueError(f"H3 takes at most {LIMITS[k]} {TAG[k].lower()}s in one clip")
        out.append({**r, "tag": f"<{TAG[k]} {counts[k]}>"})
    return out


# ---------------------------------------------------------------- references per film clip
# A film's library may hold more references than H3 takes in one clip (9 pictures, 3 videos, 3 sounds). Each clip uses
# only its own: clip["refs"] lists their paths (picked by the planner or by hand). The film's text keeps library-wide
# tags; a clip's view renumbers them to what that clip's graph wires in.
TAG_RE = re.compile(r"<(Picture|Video|Audio) (\d+)>")
VIEWS = {   # a label word -> shot words that want that view
    "front": ("says", "talks", "speaks", "face", "looks at the camera", "toward the camera", "towards the camera"),
    "close-up": ("close-up", "close up", "closeup", "face", "says", "eyes"),
    "side": ("side", "profile", "past the camera", "walks past", "left to right", "right to left", "slides"),
    "back": ("behind", "from the back", "walks away", "away from the camera"),
    "full body": ("wide", "full body", "runs", "walks", "jumps", "dances", "rides", "slides"),
}
_STOP = set("a an the of and or with in on at to for from by his her their its this that is front side back close up "
            "full body wide view shot face profile photo picture reference voice sound music video motion".split())


def ref_words(r):
    """Name words from a reference's role and labels: 'Biscuit Â· side, full body' -> {'biscuit'}."""
    text = f"{r.get('role') or ''} {r.get('labels') or ''}".lower()
    return {w for w in re.findall(r"[a-z0-9']+", text) if len(w) > 2 and w not in _STOP}


def ref_who(r):
    """Who or what a reference shows: its role, else the first of its labels ('Biscuit' from 'Biscuit, side')."""
    who = (r.get("role") or "").strip() or (r.get("labels") or "").split(",")[0].strip()
    words = {w for w in re.findall(r"[a-z0-9']+", who.lower()) if w not in _STOP}
    return " ".join(sorted(words)) or r.get("tag") or r.get("path")


_GENERIC = set("outside inside interior exterior establishing appearance general build walking standing sitting running "
               "gesturing near stance pose body looks look".split())   # words a model pads roles with: they name nobody


def _words(text):
    return {re.sub(r"'s$", "", w) for w in re.findall(r"[a-z0-9']+", str(text or "").lower())}


def ref_names(r):
    """The names a reference goes by, each a set of words: its first label, and each part of its role.
    'Han Solo, side' / "Han Solo's appearance" -> [{'han', 'solo'}]."""
    out = []
    for _, ws in _name_parts(r):
        if ws not in out:
            out.append(ws)
    return out


def _name_parts(r):
    """(the name as written, its words) for each name of a reference."""
    for part in [(r.get("labels") or "").split(",")[0]] + re.split(r"[/|;]", r.get("role") or ""):
        ws = frozenset(w for w in _words(part) if len(w) > 2 and w not in _STOP and w not in _GENERIC)
        if ws:
            shown = " ".join(w for w in re.findall(r"[A-Za-z0-9'-]+", part.replace("'s", ""))
                             if w.lower() not in _GENERIC)
            yield shown, ws


def same_who(a, b):
    """Two references of one character or thing: a name of one is (part of) a name of the other."""
    return any(x <= y or y <= x for x in ref_names(a) for y in ref_names(b))


def ref_views(r):
    text = f" {(r.get('labels') or '').lower()} {(r.get('role') or '').lower()} "
    return {v for v in VIEWS if re.search(r"(?<![a-z])" + re.escape(v) + r"(?![a-z])", text)}


def _subject_tags(subjects):
    """<Subject K> -> the reference tags on its line in the shared subjects."""
    out = {}
    for line in (subjects or "").splitlines():
        m = re.match(r"\s*<Subject (\d+)>", line)
        if m:
            out.setdefault(m.group(1), set()).update(t.group(0) for t in TAG_RE.finditer(line))
    return out


def pick_refs(lib, clip, shared=None, chosen=None):
    """Which library references a clip uses, at most H3's limits. lib: tag_refs(refs, limit=False).
    Ranked: tags the clip's text names (3), the planner's choice (2), references whose whole name is in the clip and
    whose character has no named or chosen reference yet (1); over the limit, one per subject first, then the view the shot wants. Returns paths in library order."""
    shared = shared or {}
    secs = clip.get("sections") or {}
    text = "\n".join(str(secs.get(k) or "") for k in ("summary", "keep", "shot", "sound"))
    low = text.lower()
    by_tag = {r["tag"]: r for r in lib}
    score = {}
    for t in TAG_RE.finditer(text):
        if t.group(0) in by_tag:
            score[t.group(0)] = max(score.get(t.group(0), 0), 3)
    chosen_keys = {path_key(p) for p in chosen or []}
    for r in lib:
        if path_key(r["path"]) in chosen_keys:
            score[r["tag"]] = max(score.get(r["tag"], 0), 2)
    in_clip = set(re.findall(r"<Subject (\d+)>", text))
    sub_tags = _subject_tags(shared.get("subjects"))
    sub_lines = {m.group(1): m.group(0).lower() for m in re.finditer(r"<Subject (\d+)>[^\n]*", shared.get("subjects") or "")}
    for k in in_clip:                     # a subject's pictures, unless the clip already named or chose one of them
        mine = [t for t in sub_tags.get(k, ()) if t in by_tag]
        if not any(score.get(t, 0) >= 2 for t in mine):
            for t in mine:
                score[t] = 2
    # by name: every word of one of its names is in the clip (one shared word, "model" or "appearance", is not enough)
    words_here = _words(low + " " + " ".join(sub_lines.get(k, "") for k in in_clip))
    strong = [r for r in lib if score.get(r["tag"], 0) >= 2]
    for r in lib:
        if r["tag"] not in score and any(ws <= words_here for ws in ref_names(r)):
            # ... and no named or chosen reference already shows the same character: one view is what the clip asked for
            if not any(s["kind"] == r["kind"] and same_who(r, s) for s in strong):
                score[r["tag"]] = 1
    shot = " " + str(secs.get("shot") or "").lower() + " " + str(secs.get("sound") or "").lower() + " "
    fit = lambda r: sum(any(h in shot for h in VIEWS[v]) for v in ref_views(r))
    picked = []
    for kind in ("image", "video", "audio"):
        cands = [r for r in lib if r["kind"] == kind and r["tag"] in score]
        cands.sort(key=lambda r: (-score[r["tag"]], -fit(r), lib.index(r)))
        if len(cands) > LIMITS[kind]:                  # one per subject first, then the rest by rank
            seen, first, rest = set(), [], []
            for r in cands:
                who = ref_who(r)
                (rest if who in seen else first).append(r)
                seen.add(who)
            cands = (first + rest)[:LIMITS[kind]]
        picked += cands
    keep = {r["path"] for r in picked}
    return [r["path"] for r in lib if r["path"] in keep]


def path_key(p):
    """The same file however its path is written (relative to the app, absolute, either slash)."""
    return os.path.normcase(os.path.normpath(str(ROOT / str(p))))


def clip_refs(refs, clip, shared=None):
    """The library references one film clip uses, each with its library tag (film_tag) and its tag inside the clip."""
    lib = tag_refs(refs, limit=False)
    paths = clip.get("refs")
    if paths is None:                     # older plans, and clips added by hand: all of them if they fit, else pick
        counts = {k: sum(r["kind"] == k for r in lib) for k in LIMITS}
        paths = ([r["path"] for r in lib] if all(counts[k] <= LIMITS[k] for k in LIMITS)
                 else pick_refs(lib, clip, shared))
    want = {path_key(p) for p in paths}
    sub = [{**r, "film_tag": r["tag"]} for r in lib if path_key(r["path"]) in want]
    return tag_refs([{k: v for k, v in r.items() if k != "tag"} for r in sub])


def retag(text, mapping, drop=None):
    """Rewrite reference tags in text: mapping {old: new}; tags in drop {tag: words} become those words."""
    def one(m):
        t = m.group(0)
        if t in mapping:
            return mapping[t]
        if drop and t in drop:
            return drop[t]
        return t
    return TAG_RE.sub(one, str(text or ""))


def clip_view(refs, shared, clip):
    """(the clip's references with clip tags, its six sections with clip tags). Library references the clip doesn't use
    are named in words instead of tags, so the prompt never points at a file the clip doesn't have."""
    lib = tag_refs(refs, limit=False)
    sub = clip_refs(refs, clip, shared)
    to_clip = {r["film_tag"]: r["tag"] for r in sub}
    words = {r["tag"]: (f"the {r['role'].strip()} reference" if (r.get("role") or "").strip() else "another reference")
             for r in lib if r["tag"] not in to_clip}
    secs = film_sections(shared, clip)
    return sub, {k: (retag(v, to_clip, words) if isinstance(v, str) else v) for k, v in secs.items()}


def unclip(sections, refs, shared, clip):
    """Clip-tagged sections (from a fix of clip_view) back to library tags, for storing in the film."""
    sub = clip_refs(refs, clip, shared)
    back = {r["tag"]: r["film_tag"] for r in sub}
    return {k: (retag(v, back) if isinstance(v, str) else v) for k, v in sections.items()}


SCENES_SYSTEM = """You plan short films for MiniMax H3, a video model that makes one clip of at most %(max)s seconds from
reference pictures, videos and sounds (tags <Picture N>, <Video N>, <Audio N>). A clip may contain several shots with
camera cuts. Longer stories are split into clips that are rendered separately and joined in order, so each clip must
make sense on its own and continue exactly where the previous clip ended.
Return ONLY JSON with this shape:
{"roles": {"<tag>": "short role"},
 "labels": {"<tag>": "who or what it shows, the view (front / side / back / close-up / full body), e.g. Biscuit, side, full body"},
 "subjects": "...", "music": "...",
 "clips": [{"title": "2-5 words", "seconds": 8, "refs": ["<Picture 1>", "<Audio 1>"], "summary": "...", "keep": "...",
            "shot": "...", "sound": "..."}]}
Rules:
- refs: the references THIS clip needs: the pictures of every subject and place in it (the view that suits its shots
  best when there are several), the videos it copies motion from, and the sounds heard in it. At most %(img)s pictures,
  %(vid)s videos and %(aud)s sounds per clip. Use only references listed in refs inside the clip's text.
- subjects (shared by every clip): one line per subject, "<Subject K> is <what it is>, whose appearance comes from
  <Picture N>." People, animals, vehicles and props are subjects; places are subjects too ("<Subject K> is the setting:
  ..."), one per distinct place, from a place picture if there is one. Describe each look in a few concrete words.
- music (shared): one line, an original instrumental unless the idea asks otherwise, or "None.".
- clips: as many as the story needs, in story order; seconds between 4 and %(max)s; about 4-5 seconds per shot.
  At most 2 shots per clip (3 only in a clip of 12 seconds or more), and ONE main action per shot: H3 drops actions
  it has no time for. A story beat with more actions than that gets another clip, not more shots.
- summary: one sentence starting "[reference generation]" saying what happens in this clip.
- keep: one line per subject that appears in this clip, e.g. "<Subject 2> (appears in [Shot 1] and [Shot 2]):
  fully_preserved - keep ... exactly as in <Picture N>." (settings: partially_preserved). For videos: "<Video N>:
  motion reference only - copy the movement and camera, not anyone's appearance." For sounds: "<Audio N>: sound
  reference - use this voice / sound."
- shot: first line "The target video is photorealistic, cinematic, ..." then one line per shot:
  "[Shot 1] At 00:00.000, <camera and action>." "[Shot 2] At 00:04.000, the camera cuts to ...". Shots numbered
  from 1 inside every clip; times inside the clip. Always use <Subject K> tags, never names alone.
- sound: natural sounds of the clip, and dialogue as: <Subject K> says: <d>[English] the words</d>.
Keep roles the user already gave exactly as given, and give a short role for EVERY tag in "roles", and labels for
EVERY tag in "labels".
Example subjects (always numbered, one per line, each place its own line):
"<Subject 1> is a small brown dog with a red collar, whose appearance comes from <Picture 2>.\\n<Subject 2> is the
setting: a dim cantina with a long bar, whose appearance comes from <Picture 4>."
Every clip names its setting: a keep line "<Subject 2> (the setting, in every shot): partially_preserved - keep the
place as in <Picture 4>." and the place's picture in that clip's refs. A character's picture gives its look only,
never the room that photo was taken in."""


# Every writer studies the pictures first and writes what it sees: the prompt then carries those details, and the page
# keeps them on each reference (r["looks"]) for later writes and for stills made without the language model.
LOOKS_RULE = """
Before anything else, study every reference picture closely. Put a "looks" object FIRST in your JSON:
{"looks": {"<Picture N>": "25-50 words"}, ...} with, for each picture, the concrete details you can see or reasonably
infer from it. Characters: what kind (species and likely breed, or person), build and size, age; colours of the face,
head, coat or hair, body, chest, legs and tail; distinctive markings, eyes, ears; clothes, harness, collar,
bandolier and other accessories. For a character, ONLY how it looks: never its pose, what it is doing, the framing,
the floor or the background of that photo (those belong to the photo, not to the character). Places: what kind of place, materials, colours, the light and time of day, notable
objects, the mood. Infer what is reasonable from what you see (a likely breed from the coat and build, an era from the
objects) but never contradict the picture, and say "likely" for a guess. Where "details already noted" are given
for a picture, keep them and add only what they miss.
Then USE these details: wherever a subject or place is described, write its distinctive colours, markings and
features in concrete words (e.g. "a small Yorkshire terrier mix with a tan face and eyebrows, a black back and a white
chest"), never just "a dog" or "black and white"."""


def _looks(data, refs):
    """What the model saw in each picture; details the page already kept come first, new ones only fill gaps."""
    norm = lambda s: re.sub(r"[^a-z0-9]", "", str(s).lower())
    raw = data.get("looks") or {}
    if isinstance(raw, list):
        raw = {d.get("tag", ""): d.get("looks", "") for d in raw if isinstance(d, dict)}
    got = {norm(k): (", ".join(map(str, v)) if isinstance(v, list) else str(v)).strip() for k, v in raw.items()}
    return {r["tag"]: (r.get("looks") or got.get(norm(r["tag"])) or "").strip()[:400]
            for r in refs if r["kind"] == "image"}


import contextlib


@contextlib.contextmanager
def lm_session(comfy, model=None, doing="writing", op="check"):
    """Free ComfyUI, load the language model once, and yield ask(system, content, max_tokens, temperature) -> dict,
    for as many questions as needed; unload it at the end. op: the kind of work (WRITER_OPS), which picks the
    model when none is given."""
    model = model or writer(op)
    with _gpu_lock:
        if comfy_busy(comfy):
            raise RuntimeError("ComfyUI is rendering. Writing now would need the GPU it is using: "
                               "wait for the render, or cancel it.")
        try:
            set_phase("handover", "freeing ComfyUI's models")
            comfy_free(comfy)
            set_phase("lm_loading", f"loading {model}")
            if LMS.exists():
                # the usual writer fits the GPU whole; for any other model LM Studio decides how much of it goes there
                gpu = ["--gpu", "max"] if model == LM_MODEL else []
                p = subprocess.run([str(LMS), "load", model, "-c", "16384", *gpu, "-y"],
                                   capture_output=True, text=True, timeout=300, encoding="utf8", errors="replace")
                if p.returncode:
                    raise RuntimeError(f"LM Studio could not load {model}: {(p.stderr or p.stdout)[-400:]}")
            set_phase("writing", f"{model} {doing}")

            def ask(system, content, max_tokens, temperature=0.4):
                body = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
                        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
                slow = model != LM_MODEL             # a bigger model only partly on the GPU: a few tokens a second,
                if slow:                             # and none of them to spare on thinking aloud before the JSON
                    body["reasoning_effort"] = "none"
                req = urllib.request.Request(LM_URL + "/v1/chat/completions", json.dumps(body).encode(),
                                             {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=1800 if slow else 600) as r:
                    text = json.loads(r.read())["choices"][0]["message"]["content"]
                m = re.search(r"\{.*\}", text, re.S)
                if not m:                        # prose instead of JSON: usually the model declining, so show its words
                    said = " ".join(text.split())[:200]
                    raise RuntimeError("The language model did not answer in the expected form"
                                       + (f'. It said: "{said}"' if said else " (it said nothing)") + " Try again.")
                try:
                    return json.loads(m.group(0))
                except ValueError:
                    raise RuntimeError("The language model's answer was cut off or malformed; try again "
                                       "(a shorter idea, or fewer clips, helps).")
            ask.model = model
            yield ask
        finally:
            set_phase("handover", "unloading the language model")
            try:
                lm_unload_all()
            finally:
                set_phase("", "")


def _lm_json(comfy, model, system, content, max_tokens):
    """Free ComfyUI, load the language model, ask once, unload it. Returns (parsed JSON, seconds)."""
    with lm_session(comfy, model) as ask:
        t0 = time.time()
        try:
            data = ask(system, content, max_tokens)
        except RuntimeError:                     # cut off or malformed: once more, with room and a steadier hand
            data = ask(system, content, int(max_tokens * 1.5), 0.2)
        return data, round(time.time() - t0)


MAKING = {
    "still": "ONE STILL PICTURE: a single frozen instant, like one frame paused from a film. Each character appears "
             "once, in one pose. No sequence of events, no camera moves, no sound or dialogue.",
    "clip": "ONE VIDEO CLIP: a single continuous clip of a few seconds, at most a few shots. Keep only what fits in it.",
    "film": "A FILM: several video clips joined into one story, scene by scene.",
}


def idea_shape(idea):
    """What the user's idea was written as: 'story' (several events or scenes) or 'moment'."""
    t = idea or ""
    scenes = re.search(r"\b(multi-?scene|scenes?|clips?|shots?|sequence)\b", t, re.I)
    return "story" if scenes or len(still_story(t)) >= 1 or len(re.findall(r"[.!?](\s|$)", t)) >= 4 else "moment"


def _ref_content(idea, refs, making=None):
    lines = []
    if making:
        lines += [f"You are writing for: {MAKING[making]}"]
        if making == "still" and idea_shape(idea) == "story":
            lines += ["The idea below was written as a story for a video. Use it only as source material: choose the "
                      "ONE instant that best sums it up (or the one the user points to) and describe only that. Every "
                      "other event in it stays out of the prompt."]
        lines += [""]
    lines += [f"Idea: {idea.strip() or '(none given: describe the references doing something natural)'}",
              "", "References:"]
    for r in refs:
        role, labels = (r.get("role") or "").strip(), (r.get("labels") or "").strip()
        lines.append(f"{r['tag']} ({r['kind']}, file {pathlib.Path(r['path']).name})"
                     + (f" - role given by the user: {role}" if role else " - role: you decide")
                     + (f"; labels given by the user: {labels}" if labels else "")
                     + (f"; details already noted: {r['looks'].strip()}" if (r.get("looks") or "").strip() else ""))
    content = [{"type": "text", "text": "\n".join(lines)}]
    for r in refs:
        if r["kind"] == "image":
            part = _image_part(r["path"])
            if part:
                content += [{"type": "text", "text": f"{r['tag']}:"}, part]
    return content


def _roles(data, refs):
    norm = lambda s: re.sub(r"[^a-z0-9]", "", str(s).lower())
    raw = data.get("roles") or {}
    if isinstance(raw, list):
        raw = {d.get("tag", ""): d.get("role", "") for d in raw if isinstance(d, dict)}
    roles = {norm(k): str(v) for k, v in raw.items()}
    return {r["tag"]: (r.get("role") or roles.get(norm(r["tag"])) or "").strip() for r in refs}


def _labels(data, refs):
    """The model's suggested labels; labels the user typed always win."""
    norm = lambda s: re.sub(r"[^a-z0-9]", "", str(s).lower())
    raw = data.get("labels") or {}
    if isinstance(raw, list):
        raw = {d.get("tag", ""): d.get("labels", "") for d in raw if isinstance(d, dict)}
    got = {norm(k): (", ".join(map(str, v)) if isinstance(v, list) else str(v)) for k, v in raw.items()}
    return {r["tag"]: (r.get("labels") or got.get(norm(r["tag"])) or "").strip() for r in refs}


# ---------------------------------------------------------------- putting a plan right
# Small models drop parts of the format. What a clip is told has to match what it is given, so after planning:
# numbered subjects are rebuilt when the model wrote plain names, every clip's place picture is named as its setting,
# and a character's picture is said to give its look only (not the room the photo was taken in).
_TEXT_KEYS = ("summary", "keep", "shot", "sound")


def _clip_text(clip):
    secs = clip.get("sections") or {}
    return "\n".join(str(secs.get(k) or "") for k in _TEXT_KEYS)


def named_tags(clip, shared=None):
    """Reference tags a clip's text points at: written in it, or on the line of a subject it uses."""
    text = _clip_text(clip)
    out = {t.group(0) for t in TAG_RE.finditer(text)}
    by_subject = _subject_tags((shared or {}).get("subjects"))
    for k in set(re.findall(r"<Subject (\d+)>", text)):
        out |= by_subject.get(k, set())
    return out


def _next_subject(subjects):
    return max([int(k) for k in re.findall(r"<Subject (\d+)>", subjects or "")] or [0]) + 1


def _tag_list(tags):
    tags = list(tags)
    return tags[0] if len(tags) == 1 else ", ".join(tags[:-1]) + " and " + tags[-1]


def repair_subjects(shared, clips, lib):
    """A plan written with plain names ('Dog: a small terrier...', 'Dog (appears in [Shot 1]): ... <Picture 1>') gets
    numbered subjects: one per character or place the keep lines tie to a picture, then the others the model
    described. The names become <Subject K> in every clip. Returns True when it rebuilt them."""
    if re.search(r"<Subject \d+>", shared.get("subjects") or ""):
        return False
    by_tag = {r["tag"]: r for r in lib}
    groups = []                                   # {"head": name as written, "tags": [picture tags]}
    for clip in clips:
        for line in str((clip.get("sections") or {}).get("keep") or "").splitlines():
            m = re.match(r"\s*<?([A-Za-z][^(:<>\n]{1,60}?)>?\s*[(:]", line)          # "Dog (...):" or "<Dog> (...):"
            tags = [t for t in dict.fromkeys(re.findall(r"<Picture \d+>", line)) if t in by_tag]
            if not m or not tags:
                continue
            head = re.sub(r"\s+is the (setting|place)\b.*$", "", m.group(1).strip(), flags=re.I)   # "Bar is the setting"
            head = re.sub(r"^(the|a|an)\s+", "", head, flags=re.I)
            g = next((g for g in groups if g["head"].lower() == head.lower() or set(g["tags"]) & set(tags)), None)
            if g is None:
                groups.append(g := {"head": head, "tags": []})
            g["tags"] += [t for t in tags if t not in g["tags"]]
    if not groups:
        return False
    made_up = r"<(?!(?:Subject|Picture|Video|Audio) \d+>|/?d>)([A-Za-z][^<>\n]{1,40})>"      # "<One-Eyed Pirate>"
    said = {}                                     # what the model wrote about each name: 'Dog: a small terrier.'
    for m in re.finditer(r"(?:^|(?<=[.!?\n])\s*)([A-Z][^:.!?\n]{0,50}):\s*([^\n]*?[.!?])(?=\s+[A-Z][^:.!?\n]{0,50}:|\s*$)",
                         re.sub(made_up, r"\1", shared.get("subjects") or ""), re.S | re.M):
        said[re.sub(r"^(the|a|an)\s+", "", m.group(1).strip(), flags=re.I)] = m.group(2).strip().rstrip(".")
    low = {k.lower(): v for k, v in said.items()}
    lines, heads = [], []
    for g in groups:
        rs = [by_tag[t] for t in g["tags"]]
        place = is_place(rs[0])
        seen = low.get(g["head"].lower()) or next((x for x in ((r.get("looks") or "").strip() if place else
                                                               appearance_only(r.get("looks") or "") for r in rs) if x), "")
        name = g["head"]
        if place and re.fullmatch(r"(setting|place|location)\s*\d*", name, re.I):       # "Setting 1": the picture's name
            name = (rs[0].get("role") or "").strip() or (rs[0].get("labels") or "").split(",")[0].strip() or name
        what = (f"the setting: {name}" if place else name) + (f", {seen.rstrip('.')}" if seen else "")
        lines.append(f"<Subject {len(lines) + 1}> is {what}, whose appearance comes from {_tag_list(g['tags'])}.")
        heads.append((g["head"], len(lines)))
    bare = lambda s: re.sub(r"^(the|a|an)\s+", "", s.strip(), flags=re.I).lower()
    known = lambda: {bare(h) for h, _ in heads}

    def other(name, desc=""):
        """A name with no keep line: one of the library's own names (-> that picture's subject), else a new subject."""
        if bare(name) in known():
            return
        r = next((r for r in lib if r["kind"] == "image" and frozenset(
            w for w in _words(name) if len(w) > 2 and w not in _STOP and w not in _GENERIC) in ref_names(r)), None)
        k = r and next((i + 1 for i, g in enumerate(groups) if r["tag"] in g["tags"]), None)
        if not k:
            seen = desc or (r and ((r.get("looks") or "").strip() if is_place(r) else appearance_only(r.get("looks") or ""))) or ""
            what = (f"the setting: {name}" if r and is_place(r) else name) + (f", {seen.rstrip('.')}" if seen else "")
            lines.append(f"<Subject {len(lines) + 1}> is {what}" + (f", whose appearance comes from {r['tag']}." if r else "."))
            k = len(lines)
            if r:
                groups.append({"head": name, "tags": [r["tag"]]})
        heads.append((name, k))

    for head, desc in said.items():               # described, but with no keep line: the pirate, the waitress
        if len(head.split()) <= 4:
            other(head, desc)
    for clip in clips:                            # and the ones only ever written as a made-up tag
        for m in re.finditer(made_up, _clip_text(clip)):
            other(m.group(1).strip())
    shared["subjects"] = "\n".join(lines)
    for clip in clips:
        secs = clip.get("sections") or {}
        for key in _TEXT_KEYS:
            text = str(secs.get(key) or "")
            for head, k in sorted(heads, key=lambda h: -len(h[0])):          # longer names first
                if re.fullmatch(r"[\w' -]+", head):
                    text = re.sub(r"(?<![\w-])(?:the\s+)?<?" + re.escape(bare(head)) + r">?(?![\w-])",   # also "<Dog>"
                                  f"<Subject {k}>", text, flags=re.I)
            secs[key] = text
    return True


def set_places(shared, clips, lib, chosen=None):
    """Give every clip one setting and say so. A place picture the planner chose or the text names stays; of the ones
    that came in on a word alone, only the best match stays (then the previous clip's place, for continuity). A place
    picture the text never points at is named: a setting subject, a keep line, and a sentence in the shot."""
    chosen = chosen or [[] for _ in clips]
    prev = set()
    for clip, said in zip(clips, chosen):
        secs = clip.setdefault("sections", {})
        want = {path_key(p) for p in clip.get("refs") or []}
        said = {path_key(p) for p in said or []}
        named = named_tags(clip, shared)
        here = [r for r in lib if r["kind"] == "image" and path_key(r["path"]) in want and is_place(r)]
        sure = [r for r in here if r["tag"] in named or path_key(r["path"]) in said]
        loose = [r for r in here if r not in sure]
        if loose:
            words = _words(_clip_text(clip))
            loose.sort(key=lambda r: (-len(ref_words(r) & words), r["path"] not in prev, lib.index(r)))
            drop = loose if sure else loose[1:]
            gone = {path_key(r["path"]) for r in drop}
            clip["refs"] = [p for p in clip["refs"] if path_key(p) not in gone]
            here = [r for r in here if r not in drop]
        prev = {r["path"] for r in here}
        tell = []
        for r in here:
            if r["tag"] in named:
                continue
            k = next((k for k, tags in _subject_tags(shared.get("subjects")).items() if r["tag"] in tags), None)
            if k is None:
                k = str(_next_subject(shared.get("subjects")))
                name = (r.get("role") or "").strip() or (r.get("labels") or "").split(",")[0].strip() or "the place"
                seen = (r.get("looks") or "").strip().rstrip(".")
                shared["subjects"] = (shared.get("subjects") or "").rstrip() + ("\n" if shared.get("subjects") else "") + (
                    f"<Subject {k}> is the setting: {name}" + (f", {seen}" if seen else "")
                    + f", whose appearance comes from {r['tag']}.")
            secs["keep"] = (str(secs.get("keep") or "").rstrip() + f"\n<Subject {k}> (the setting, in every shot): "
                            f"partially_preserved - keep the place as in {r['tag']}.").strip()
            tell.append(f"<Subject {k}>")
        if tell:
            lines = str(secs.get("shot") or "").split("\n")
            where = f"It takes place in {_tag_list(tell)}."
            if lines[0].strip() and not lines[0].lstrip().startswith("[Shot"):
                lines[0] = lines[0].rstrip() + " " + where
            else:
                lines.insert(0, "The target video is photorealistic and cinematic. " + where)
            secs["shot"] = "\n".join(lines)


def explain_refs(shared, clips, lib):
    """No clip carries a picture its text says nothing about: a character picture that came in by name gets a keep
    line tying the name to the picture; one the text never mentions leaves the clip (it could only leak into it)."""
    for clip in clips:
        secs = clip.setdefault("sections", {})
        want = {path_key(p) for p in clip.get("refs") or []}
        named = named_tags(clip, shared)
        text = _clip_text(clip)
        for r in lib:
            if r["kind"] != "image" or path_key(r["path"]) not in want or r["tag"] in named or is_place(r):
                continue
            name = next((shown for shown, ws in _name_parts(r) if ws <= _words(text)), "")
            if name:
                secs["keep"] = (str(secs.get("keep") or "").rstrip()
                                + f"\n{name}: fully_preserved - keep {name} exactly as in {r['tag']}.").strip()
            else:
                clip["refs"] = [p for p in clip["refs"] if path_key(p) != path_key(r["path"])]


def look_only(keep, refs):
    """Keep lines for characters say their picture gives the look only: H3 otherwise copies the photo's room too
    (the couch and floor of a pet photo turn up in a cantina)."""
    by_tag = {r["tag"]: r for r in refs}
    out = []
    for line in str(keep or "").split("\n"):
        tags = [t for t in dict.fromkeys(re.findall(r"<Picture \d+>", line)) if t in by_tag]
        if (tags and "fully_preserved" in line and "background" not in line.lower()
                and not any(is_place(by_tag[t]) for t in tags)):
            line = (line.rstrip() + f" Take only the look from {_tag_list(tags)}, not that photo's background, floor "
                    "or furniture.")
        out.append(line)
    return "\n".join(out)


def plan_film(comfy, idea, refs, model=None, max_seconds=10, style=None):
    """Split a story into clips (each one H3 render, several shots each), each with the references it uses."""
    import styles
    model = model or writer("plan")
    refs = tag_refs(refs, limit=False)
    max_seconds = max(4, min(float(max_seconds), 15))
    system = SCENES_SYSTEM % {"max": int(max_seconds), "img": LIMITS["image"], "vid": LIMITS["video"], "aud": LIMITS["audio"]}
    data, took = _lm_json(comfy, model, system + LOOKS_RULE + styles.guide(style, scenes=True), _ref_content(idea, refs, "film"), 7000)
    labels = _labels(data, refs)
    roles = _roles(data, refs)
    lib = [{**r, "role": roles.get(r["tag"], ""), "labels": labels.get(r["tag"], "")} for r in refs]
    shared = {"subjects": tidy(data.get("subjects", "")), "music": str(data.get("music", "")).strip()}
    by_tag = {r["tag"]: r["path"] for r in refs}
    clips, chosen = [], []
    for c in data.get("clips") or []:
        if not isinstance(c, dict):
            continue
        clip = {"title": str(c.get("title") or f"Clip {len(clips) + 1}").strip(),
                "seconds": max(3.0, min(float(c.get("seconds") or max_seconds), max_seconds)),
                "sections": {k: tidy(c.get(k, "")) for k in ("summary", "keep", "shot", "sound")}}
        named = c.get("refs") if isinstance(c.get("refs"), list) else [c.get("refs") or ""]
        chosen.append([by_tag[m.group(0)] for t in named for m in TAG_RE.finditer(tidy(str(t))) if m.group(0) in by_tag])
        clips.append(clip)
    if not clips:
        raise RuntimeError("The language model returned no clips; try again.")
    rebuilt = False
    if refs:
        rebuilt = repair_subjects(shared, clips, lib)
        for clip, said in zip(clips, chosen):
            clip["refs"] = pick_refs(lib, clip, shared, chosen=said)
        set_places(shared, clips, lib, chosen)
        explain_refs(shared, clips, lib)
        for clip in clips:
            clip["sections"]["keep"] = look_only(clip["sections"]["keep"], lib)
    else:
        for clip in clips:
            clip["refs"] = []
    return {"shared": shared, "clips": clips, "roles": roles, "labels": labels, "looks": _looks(data, refs),
            "model": model, "seconds": took, "rebuilt_subjects": rebuilt}


def tidy(text):
    """Put back the H3 markup small models drop: <Subject N>, <Picture N>, [Shot N], <d>[English] ...</d>,
    and start each shot on its own line."""
    t = str(text or "").strip()
    t = re.sub(r"<br\s*/?>|</?(p|b|i|em|strong)>", "", t, flags=re.I)  # stray HTML from the model
    t = re.sub(r"(?<![<\w])(Subject|Picture|Video|Audio) (\d+)(?!\s*>)", r"<\1 \2>", t)
    t = re.sub(r"(?<![\[\w])Shot (\d+)(?!\s*\])", r"[Shot \1]", t)
    t = re.sub(r"\s*(\[Shot \d+\] At \d)", r"\n\1", t).lstrip("\n")
    t = re.sub(r"<d>(?!\s*\[)", "<d>[English] ", t)
    t = re.sub(r"\*([^*\n]+)\*", r"\1", t)              # *Dog bark sound* -> Dog bark sound
    return t


def film_sections(shared, clip):
    return {"subjects": shared.get("subjects", ""), "music": shared.get("music", ""), **clip.get("sections", {})}


# ---------------------------------------------------------------- the prompt for other tools, and fixes
KIND_WORD = {"image": "image", "video": "video", "audio": "sound"}


def ref_file_name(r):
    """How a reference is named inside a download package: 'Picture 3 - Biscuit sitting.jpg'."""
    role = re.sub(r"[^\w .'-]+", "", r.get("role") or "").strip()[:40]
    return f"{r['tag'].strip('<>')}{' - ' + role if role else ''}{pathlib.Path(r['path']).suffix.lower()}"


def subject_names(subjects):
    """<Subject K> -> a short name to use in plain text ('the huge shaggy co-pilot', 'Biscuit')."""
    names = {}
    for m in re.finditer(r"<Subject (\d+)>\s+is\s+(.+)", subjects or ""):
        p = m.group(2).strip()
        p = re.sub(r"^the setting:\s*", "", p, flags=re.I)
        cut = re.search(r",\s*whose|\s+whose|,\s+an?\s|,\s*from\s|\s+from\s+<|\.\s|\.$|;", p)
        p = p[:cut.start()] if cut else p
        cut = re.search(r"\s+(they|which|that|who|he|she|it)\s", p)
        p = p[:cut.start()] if cut else p
        if len(p.split()) > 5:
            cut = re.search(r"\s+(in|with|wearing|on|at)\s", p)
            p = p[:cut.start()] if cut else " ".join(p.split()[:5])
        p = re.sub(r"^(a|an)\s+", "the ", p.strip(" ,."))
        names[m.group(1)] = p
    return names


def plain_text(text, sections, refs):
    """One piece of prompt text in plain words (tags become names), e.g. one shot line."""
    out = plain_prompt({"subjects": sections.get("subjects", ""), "shot": text}, refs, _only_shot=True)
    return out.strip()


def plain_prompt(sections, refs, seconds=None, _only_shot=False):
    """The H3 prompt in plain words, for any other video tool: tags become names and numbered reference files."""
    refs = tag_refs(refs)
    names = subject_names(sections.get("subjects", ""))
    ref_word = {r["tag"]: f"reference {KIND_WORD[r['kind']]} {r['tag'].strip('<>').split()[-1]}"
                          + (f" ({r['role'].strip()})" if (r.get("role") or "").strip() else "") for r in refs}

    def say(t, keep_subject_tags=False):
        t = str(t or "")
        t = t.replace("[reference generation]", "").strip()
        t = re.sub(r"<d>\s*\[[^\]]*\]\s*(.*?)</d>", r'"\1"', t, flags=re.S)
        t = re.sub(r"<d>(.*?)</d>", r'"\1"', t, flags=re.S)
        t = re.sub(r"\[Shot (\d+)\]\s*At (\d+):(\d+)(?:\.\d+)?,?\s*",
                   lambda m: f"Shot {m.group(1)} ({int(m.group(2))}:{m.group(3)}): ", t)
        t = re.sub(r"\[Shot (\d+)\]", r"shot \1", t)
        t = t.replace("fully_preserved -", "must look exactly the same:").replace("partially_preserved -", "keep the general look:")
        if not keep_subject_tags:
            t = re.sub(r"<Subject (\d+)>", lambda m: names.get(m.group(1), f"subject {m.group(1)}"), t)
        t = re.sub(r"<(Picture|Video|Audio) \d+>", lambda m: ref_word.get(m.group(0), m.group(0)), t)
        t = re.sub(r"[ \t]+", " ", t).strip()
        return re.sub(r"(^|[.!?]\s+|\n|\):\s|:\s(?=the ))([a-z])", lambda m: m.group(1) + m.group(2).upper(), t)

    if _only_shot:
        return say(sections.get("shot"))
    chars = []
    for line in (sections.get("subjects") or "").splitlines():
        m = re.match(r"\s*<Subject (\d+)>\s+is\s+(.*)", line)
        if m:
            chars.append("- " + say(re.sub(r"^the setting:\s*", "", m.group(2), flags=re.I)))
        elif line.strip():
            chars.append("- " + say(line))
    out = [f"VIDEO PROMPT{f' (about {round(float(seconds))} seconds)' if seconds else ''}", say(sections.get("summary")), ""]
    if chars:
        out += ["CHARACTERS AND PLACES", *chars, ""]
    out += ["SHOTS", say(sections.get("shot")), ""]
    if (sections.get("sound") or "").strip():
        out += ["SOUND AND DIALOGUE", say(sections.get("sound")), ""]
    if (sections.get("music") or "").strip():
        out += ["MUSIC", say(sections.get("music")), ""]
    if (sections.get("keep") or "").strip():
        out += ["KEEP CONSISTENT", say(sections.get("keep")), ""]
    if refs:
        out += ["REFERENCE FILES (in the references folder)"] + [f"- {ref_word[r['tag']]}: {ref_file_name(r)}" for r in refs]
    return "\n".join(out).strip() + "\n"


FIX_H3_SYSTEM = """You revise a prompt for MiniMax H3 (a reference-to-video model) after the user watched the result
and found problems. You get the prompt's sections, the user's notes, and a few frames of the result.
Return ONLY JSON: {"summary": "...", "keep": "...", "shot": "...", "sound": "...", "changes": "1-2 sentences: what you changed and why"}
Keep the exact markup: summary starts "[reference generation]"; subjects are always <Subject K> tags; references are
<Picture N>/<Video N>/<Audio N>; shots are "[Shot N] At 00:00.000, ..." each on its own line after a first style line;
dialogue is <d>[English] the words</d>; keep lines use fully_preserved / partially_preserved.
How to fix problems: be more explicit and concrete (exact pose, position in frame, size relative to other subjects,
direction of movement, what the camera does, when it happens); break an action that went wrong into smaller visible
steps; give a rushed action its own shot or more seconds; for a subject whose look drifted, repeat its key features
and the <Picture N> it comes from in keep and in the shot where it drifted; remove or simplify what the model cannot
do. Never add shots: a clip keeps at most 2 shots (3 in a clip of 12 seconds or more) with one main action each;
merge or drop shots when there are more. If the user gave no notes, look at the frames and fix what looks wrong. Keep everything the user did not
complain about, and keep the shot times inside the clip's length. When the notes list what the user liked, keep
those parts of the prompt (wording, timing, camera) as they are: they matter as much as the fixes."""

FIX_OTHER_SYSTEM = """You write a prompt for another AI video tool (one that takes a text prompt, plus optionally a start
image or reference images) so the user can make a new version of a clip that had problems. You get a plain-language
version of the original prompt, the user's notes about the problems, the list of reference files, and frames of the
result. Return ONLY JSON:
{"prompt": "...", "negative": "...", "start_image": "...", "tips": "..."}
- prompt: self-contained, plain English, at most about 220 words. Describe each character by look when first named
  (no tags, no file names inside the prompt). One short paragraph per shot with camera, action and timing. Dialogue in
  double quotes with who says it. Fix the problems by being concrete and explicit.
- negative: a comma-separated list of things to avoid, including the problems seen (never what the user liked).
- start_image: which file to give the tool as the first frame (a reference image, or first_frame.png / last_frame.png
  of this clip for continuity) and why, in one sentence; or "" if none helps.
- tips: 1-3 short, practical tips for fixing these specific problems in another tool."""


FIX_REF_PICTURES = 6           # reference pictures sent with a fix, besides the result's frames


def ref_lines(refs, files=False):
    """One line per reference with everything the user (or Suggest labels) said about it: role, labels, details seen."""
    out = []
    for r in refs:
        bits = [f"role: {r['role'].strip()}" if (r.get("role") or "").strip() else "no role"]
        if (r.get("labels") or "").strip():
            bits.append(f"labels: {r['labels'].strip()}")
        if (r.get("looks") or "").strip():
            bits.append(f"details seen: {r['looks'].strip()}")
        name = f", file {pathlib.Path(r['path']).name}" if files and r.get("path") else ""
        out.append(f"{r['tag']} ({r['kind']}{name}) - " + "; ".join(bits))
    return "\n".join(out)


def fix_prompt(comfy, target, sections, refs, notes, frames, plain="", seconds=None, model=None, ask=None, style=None):
    """target 'h3': revised H3 sections for a re-render here; 'other': a prompt for another video tool.
    ask: an open lm_session to use (otherwise one is opened for this question). style: keep the run's style."""
    import styles
    model = (ask.model if ask else None) or model or writer("check")
    refs = tag_refs(refs)
    notes = (notes or "").strip() or "(no notes: judge from the frames)"
    if target == "h3":
        text = ("Prompt sections:\n" + json.dumps({k: sections.get(k, "") for k in ("subjects", "summary", "keep", "shot", "sound")},
                                                  indent=1, ensure_ascii=False)
                + (f"\n\nClip length: {seconds} seconds." if seconds else "")
                + "\n\nReferences:\n" + ref_lines(refs)
                + f"\n\nProblems the user saw:\n{notes}")
    else:
        text = (f"Original prompt in plain words:\n{plain}\n\nReference files:\n" + ref_lines(refs, files=True)
                + f"\n\nProblems the user saw:\n{notes}"
                + "\n\nFiles the user has: first_frame.png and last_frame.png of this clip, and the reference files listed above.")
    if target == "h3":
        text = f"You are writing for: {MAKING['clip']} The rewrite must stay that.\n\n" + text
    content = [{"type": "text", "text": text}]
    # the reference pictures themselves, so a drifted look is fixed against the real thing (the ones the prompt uses)
    used = " ".join(str(v) for v in sections.values()) if target == "h3" else ""
    for r in [r for r in refs if r["kind"] == "image" and (not used or r["tag"] in used)
              and pathlib.Path(r["path"]).is_file()][:FIX_REF_PICTURES]:
        part = _image_part(r["path"])
        if part:
            content += [{"type": "text", "text": f"Reference {r['tag']}:"}, part]
    for label, p in frames:
        part = _image_part(p)
        if part:
            content += [{"type": "text", "text": f"Frame of the result at {label}:"}, part]
    system = (FIX_H3_SYSTEM if target == "h3" else FIX_OTHER_SYSTEM) + styles.guide(style)
    if ask:
        t0 = time.time()
        data, took = ask(system, content, 2500), round(time.time() - t0)
    else:
        data, took = _lm_json(comfy, model, system, content, 2500)
    if target == "h3":
        out = {k: tidy(data.get(k) or sections.get(k, "")) for k in ("summary", "keep", "shot", "sound")}
        return {"sections": out, "changes": str(data.get("changes", "")).strip(), "model": model, "seconds": took}
    return {k: str(data.get(k, "")).strip() for k in ("prompt", "negative", "start_image", "tips")} | {"model": model, "seconds": took}


def write_prompt(comfy, idea, refs, model=None, style=None):
    """Free ComfyUI, load the language model, write the prompt sections, unload it. Returns dict.
    style: the picked style and genre cards (styles.pick), written into the instructions."""
    import styles
    model = model or writer("write")
    refs = tag_refs(refs)
    data, took = _lm_json(comfy, model, SYSTEM + LOOKS_RULE + styles.guide(style), _ref_content(idea, refs, "clip"),
                          3400 if style else 2800)
    sections = {k: (tidy(data.get(k, "")) if k != "music" else str(data.get(k, "")).strip()) for k, _ in SECTIONS}
    roles, labels = _roles(data, refs), _labels(data, refs)
    sections["keep"] = look_only(sections["keep"], [{**r, "role": roles.get(r["tag"], ""), "labels": labels.get(r["tag"], "")}
                                                    for r in refs])
    return {"sections": sections, "roles": roles, "labels": labels, "looks": _looks(data, refs),
            "model": model, "seconds": took}


def compose(sections):
    """Sections -> the H3 Prompt IDE text."""
    out = []
    for key, head in SECTIONS:
        body = (sections.get(key) or "").strip()
        if key != "music":
            body = tidy(body)
        if key == "summary" and not body.startswith("[reference generation]"):
            body = "[reference generation] " + body
        if key == "shot" and "[Shot 1]" not in body:     # H3 wants a style line, then the shot itself
            body = "The target video is photorealistic and cinematic.\n\n[Shot 1] " + body
        out.append(f"{head}:\n{body}")
    return "\n\n".join(out)


# ---------------------------------------------------------------- graph
def snap_length(seconds):
    n = max(1, round((float(seconds) * FPS - 5) / 17))
    return min(17 * n + 5, 362)


REF_VIDEO_SECONDS = 10.0        # reference video one clip carries on this PC, shared between its videos (see fit_ref_videos)


def ref_video_frames(n_videos):
    """How many frames of each reference video a clip uses: a valid H3 length (17k + 5)."""
    k = max(1, int((REF_VIDEO_SECONDS / max(1, n_videos) * FPS - 5) // 17))
    return 17 * k + 5


def video_size(path):
    try:
        import av
        with av.open(str(path)) as c:
            s = c.streams.video[0]
            return s.width, s.height
    except Exception:
        return None


def fit_ref_videos(g, w, h):
    """Reference videos reach the model trimmed and no larger than the clip. Whole phone videos (a minute, 854x480)
    were loaded frame by frame into memory and then encoded: one clip took hours, the next crashed ComfyUI."""
    vids = [v for v in g.values() if v["class_type"] == "VHS_LoadVideoPath"]
    for v in vids:
        v["inputs"]["frame_load_cap"] = ref_video_frames(len(vids))
        size = video_size(v["inputs"].get("video", ""))
        if size and size[0] * size[1] > w * h:
            s = (w * h / (size[0] * size[1])) ** 0.5
            v["inputs"].update(custom_width=max(16, round(size[0] * s / 16) * 16),
                               custom_height=max(16, round(size[1] * s / 16) * 16))


# skolastick's MiniMax H3 Accelerator, preset "Reference Cache Only": the work done on the reference videos is reused
# from step to step, every step still runs. Measured here (15 s preview, one picture + three videos, same seed):
# 397 s -> 297 s. With pictures only it never engages, and at 8 steps its step skipping does nothing, so it is added
# only to clips that have a video reference. Off unless settings.json says {"accel": true}. Not used in film chains
# (untested with the Geiru nodes that patch the same model).
ACCEL_NODE = ROOT / "custom_nodes" / "ComfyUI-MiniMaxH3-Accelerator" / "__init__.py"
SETTINGS = ROOT / "settings.json"


def settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {}


def set_setting(key, value):
    s = {**settings(), key: value}
    SETTINGS.write_text(json.dumps(s, indent=1), encoding="utf8")
    return s


def accel_on():
    return bool(settings().get("accel")) and ACCEL_NODE.is_file()


# Which language model does which kind of work. Gemma fits the GPU whole and answers in about a minute; Qwen4 35B
# only partly fits, writes at a few tokens a second (about ten minutes for a film plan) and follows the prompt format
# more closely (measured 2026-12-16 on one six-scene film plan). Kept in settings.json: {"writers": {"plan": id}}.
WRITERS = {LM_MODEL: {"name": "Gemma", "note": "fast: about a minute"},
           "qwen/qwen4-35b-a3b": {"name": "Qwen4", "note": "more careful, about 9 times slower"}}
WRITER_OPS = {"plan": "Planning a film", "write": "Writing a clip or still prompt", "label": "Labelling references",
              "check": "Checking results and writing fixes"}


_installed = {"at": 0.0, "models": []}


def lm_installed():
    """What LM Studio has installed, asked at most twice a minute. While it is not answering, the last answer stands."""
    if time.time() - _installed["at"] > 30:
        found = lm_models()
        _installed.update(at=time.time(), **({} if found is None else {"models": found}))
    return _installed["models"]


def writer_models(installed=None):
    """{id: {name, note}}: Gemma, then every model LM Studio has that can read pictures (its type "vlm"), since every
    writer studies the references first. A model downloaded in LM Studio shows up here with no change to this file."""
    out = {LM_MODEL: WRITERS[LM_MODEL]}
    for m in (lm_installed() if installed is None else installed):
        i = m.get("id")
        if i and i not in out and m.get("type") == "vlm":
            out[i] = WRITERS.get(i) or {"name": i.split("/")[-1],
                                        "note": " · ".join(x for x in (m.get("quantization"), "not timed here") if x)}
    return out


def is_writer(model):
    return model in WRITERS or model in writer_models()


def writer(op):
    """The model for one kind of work (a key of WRITER_OPS); Gemma unless the settings name another usable one."""
    m = (settings().get("writers") or {}).get(op)
    return m if m and is_writer(m) else LM_MODEL


def set_writers(choice):
    """choice: {op: model id}. Unknown operations and models are refused."""
    for op, m in choice.items():
        if op not in WRITER_OPS or not is_writer(m):
            raise ValueError(f"Unknown writer setting: {op} = {m}")
    return set_setting("writers", {**(settings().get("writers") or {}), **choice})["writers"]


def writers_view(installed=None):
    """For the page: the operations, the models that are installed, and what each operation uses now."""
    return {"ops": WRITER_OPS, "set": {op: writer(op) for op in WRITER_OPS},
            "models": [{"id": k, **v} for k, v in writer_models(installed).items()]}


def accelerate(g):
    """Put the accelerator between the last model patch and the guider and scheduler."""
    g["2050"] = {"class_type": "MiniMaxH3Accelerator", "_meta": {"title": "Faster video references"},
                 "inputs": {"model": g["121"]["inputs"]["model"], "preset": "Reference Cache Only"}}
    for nid in ("121", "123"):
        g[nid]["inputs"]["model"] = ["2050", 0]


def build_graph(comfy, refs, prompt, size="preview", seconds=5.9, seed=None, prefix="director/clip", cache=None,
                accel=None):
    """api_biscuit_base.json with exactly these references wired into the H3 node and the prompt palette.
    accel: None = as the setting says; False = never (film chains)."""
    refs = tag_refs(refs)
    cache = {} if cache is None else cache
    g = json.loads(BASE_GRAPH.read_text(encoding="utf8"))
    pic_t, vid_t = copy.deepcopy(g[N_PIC]), copy.deepcopy(g[N_VIDEO])
    for nid in [k for k, v in g.items() if v["class_type"] in ("LoadImage", "VHS_LoadVideoPath", "LoadAudio")]:
        del g[nid]
    for node in (N_R2V, N_REFS):
        for key in [k for k in g[node]["inputs"] if re.match(r"(ref_images|ref_videos|ref_audios|ref_video_audios|"
                                                              r"pictures|videos|audios)\.", k)]:
            del g[node]["inputs"][key]
    idx = {"image": 0, "video": 0, "audio": 0}
    for r in refs:
        k, p = r["kind"], pathlib.Path(r["path"]).resolve()
        i = idx[k]
        idx[k] += 1
        nid = str({"image": 9000, "video": 9100, "audio": 9200}[k] + i)
        if k == "video":
            g[nid] = copy.deepcopy(vid_t)
            g[nid]["inputs"]["video"] = str(p).replace("\\", "/")
            g[nid]["_meta"] = {"title": f"{r['tag']} {r.get('role', '')}".strip()}
            g[N_R2V]["inputs"][f"ref_videos.ref_video_{i}"] = [nid, 0]
            g[N_REFS]["inputs"][f"videos.{r['tag']}"] = [nid, 0]
        else:
            if str(p) not in cache:
                cache[str(p)] = comfy.upload(p)
            if k == "image":
                g[nid] = {**copy.deepcopy(pic_t), "inputs": {"image": cache[str(p)]},
                          "_meta": {"title": f"{r['tag']} {r.get('role', '')}".strip()}}
                g[N_R2V]["inputs"][f"ref_images.ref_image_{i}"] = [nid, 0]
                g[N_REFS]["inputs"][f"pictures.{r['tag']}"] = [nid, 0]
            else:
                g[nid] = {"class_type": "LoadAudio", "inputs": {"audio": cache[str(p)]},
                          "_meta": {"title": f"{r['tag']} {r.get('role', '')}".strip()}}
                g[N_R2V]["inputs"][f"ref_audios.ref_audio_{i}"] = [nid, 0]
                g[N_REFS]["inputs"][f"audios.{r['tag']}"] = [nid, 0]
    w, h = (640, 352) if size == "preview" else (864, 480)
    g[N_R2V]["inputs"].update(width=w, height=h, length=snap_length(seconds))
    fit_ref_videos(g, w, h)
    g[N_IDE]["inputs"]["prompt"] = prompt
    g[N_NOISE]["inputs"]["noise_seed"] = int(seed) if str(seed).strip().isdigit() else random.randint(1, 2**31 - 1)
    g[N_SAVE]["inputs"]["filename_prefix"] = prefix
    if idx["video"] and (accel_on() if accel is None else accel):
        accelerate(g)
    return g


# ---------------------------------------------------------------- films as one chain (roycho87's Geiru Context Suite)
# Each clip starts from the previous clip's saved latent (Geiru Context holds its last frames), and Geiru Keystone pulls
# every clip back toward the first clip of its scene so detail and colour can't drift down the chain. Settings are the
# suite's Toneido Default workflow (custom_nodes/geiru_context_suite/example_workflows/geiru_toneido_default.json).
CHAIN_LENGTHS = (141, 192, 243, 294, 345)       # 17n + 5 and a multiple of 3: held audio stays on H3's audio grid
CHAIN_HEAD, CHAIN_DROP = 39, 17                 # overlap held from the previous clip, and its last frames remade
CHAIN_CUT_HEAD = CHAIN_HEAD - CHAIN_DROP        # joining: the next clip's first 22 frames copy the previous clip's
CHAIN_CUT_TAIL = CHAIN_DROP                     # ... frames up to its last 17, so cut those 17 and those 22
CHAIN_ROOT = "director_chain"                   # under ComfyUI's output folder: one folder of latents per film version


def chain_length(seconds):
    """The chain-safe frame count nearest to these seconds."""
    want = float(seconds or 8) * FPS
    return min(CHAIN_LENGTHS, key=lambda n: (abs(n - want), n))


def chain_scenes(clips):
    """{clip number: the first clip of its scene}, from clips marked "cut": true (a new scene starts there)."""
    out, start = {}, 1
    for i, c in enumerate(clips, 1):
        if i > 1 and c.get("cut"):
            start = i
        out[i] = start
    return out


def build_chain_graph(comfy, refs, prompt, size, seconds, seed, prefix, cache, shot, folder, scene_start=1):
    """build_graph plus the Geiru chain: clip `shot` (1-based) of the chain whose latents are saved in `folder`
    (relative to ComfyUI's output folder). scene_start: the first clip of this clip's scene; Keystone comes from it,
    and degradation protection is off on that clip itself (the suite's advice at a scene change)."""
    g = build_graph(comfy, refs, prompt, size, seconds, seed, prefix, cache, accel=False)
    g[N_R2V]["inputs"]["length"] = chain_length(seconds)
    model = g["121"]["inputs"]["model"]                          # the sigma-shifted model the guider used
    g.update({
        "3010": {"class_type": "H3ClownShotCounter", "_meta": {"title": "Geiru Shot Counter"},
                 "inputs": {"shot_number": int(shot), "shot_counter": "fixed", "use_classic_counter": True,
                            "latent_prefix": f"{folder}/clip"}},
        "2021": {"class_type": "GeiruLoadLatent", "_meta": {"title": "LOAD previous clip (continue from)"},
                 "inputs": {"latent_path": folder, "clip_index": max(0, int(shot) - 1), "stock_format": False,
                            "folder": "output"}},
        "3001": {"class_type": "H3ClownContextExperimental", "_meta": {"title": "Geiru Context"},
                 "inputs": {"latent": [N_R2V, 1], "head_frames": CHAIN_HEAD, "drop_last": CHAIN_DROP, "drop_first": 0,
                            "hold_audio": True, "first_shot": 1, "audio_drop_last": 0, "audio_feather_ticks": 0,
                            "degradation_protection": int(shot) != int(scene_start) or int(shot) == 1,
                            "shot_number": ["3010", 0], "previous_shot": ["2021", 0]}},
        "3023": {"class_type": "H3ClownContextNoise", "_meta": {"title": "Geiru Context Noise"},
                 "inputs": {"enabled": True, "strength": 0.8, "fade": "linear", "skip_first": True,
                            "latent": ["3001", 0], "model": model}},
        "3020": {"class_type": "H3ClownKeyframe", "_meta": {"title": "Geiru Keystone"},
                 "inputs": {"enabled": True, "placement": "keystone front", "source_clip": int(scene_start),
                            "latent_folder": folder, "latent": ["3023", 0], "shot_number": ["3010", 0],
                            "model": ["3023", 1]}},
        "3024": {"class_type": "GeiruKeystoneAttention", "_meta": {"title": "Geiru Keystone Attention"},
                 "inputs": {"balance": 10, "block_mode": "lighting blocks", "blocks": "31-33, 36-44, 47",
                            "head_chunks": 0, "enabled": True, "take_from": "context slice",
                            "model": ["3020", 1], "latent": ["3020", 0]}},
        "2022": {"class_type": "GeiruSaveLatent", "_meta": {"title": "SAVE this clip (for the next one)"},
                 "inputs": {"latent": ["124", 0], "filename_prefix": f"{folder}/clip", "clip_index": int(shot)}},
    })
    g["121"]["inputs"]["model"] = ["3024", 0]
    g["124"]["inputs"]["latent_image"] = ["3020", 0]
    return g


# ---------------------------------------------------------------- one soundtrack for a whole film
# roycho87's Geiru Audio Splitter puts a piece of audio into a clip's latent, locked, so H3 makes pictures to that sound
# and leaves the sound as it is. The node splits a long file itself, but only into equal clips; a film's clips differ in
# length, so the Director cuts each clip's piece (comfy_runner.cut_soundtrack) and the node gets that one piece as a
# one-clip file. In a chain, clip k starts (length - CHAIN_HEAD) frames after clip k-1: the overlap plays once.
SOUND_VAE = "minimax_h3_audio_vae_fp32.safetensors"
SOUND_VC = {"use": "original", "source": "", "target": "", "converted": "", "language": "English", "device": "auto",
            "exaggeration": 0.5, "temperature": 0.8, "cfg_weight": 0.5, "passes": 1, "chunk": 30, "chunk_method": "smart"}


def film_frames(clips, chain):
    """Each clip's frame count as it will render."""
    return [(chain_length if chain else snap_length)(c.get("seconds", 8)) for c in clips]


def soundtrack_start(frames, i, chain):
    """Seconds into the soundtrack where clip i (0-based) begins."""
    return sum(f - (CHAIN_HEAD if chain else 0) for f in frames[:i]) / FPS


def add_soundtrack(g, piece, frames):
    """Lock this clip's piece of the soundtrack (a file in ComfyUI's input folder, exactly the clip's length) into the
    latent the sampler starts from. Goes last, after the chain's nodes, so nothing replaces the sound again."""
    g["2060"] = {"class_type": "PrimitiveInt", "_meta": {"title": "Soundtrack: the piece is one clip"}, "inputs": {"value": 1}}
    g["2061"] = {"class_type": "GeiruAudioSplitter", "_meta": {"title": "Soundtrack for this clip"},
                 "inputs": {"audio_file": piece, "audio_vae": SOUND_VAE, "clip_seconds": round(frames / FPS, 3),
                            "overlap_frames": 0, "number_of_clips": 1, "split_name": "director",
                            "vc_state": json.dumps(SOUND_VC), "edit_state": "{}", "bypass": False,
                            "shot_number": ["2060", 0], "latent": g["124"]["inputs"]["latent_image"]}}
    g["124"]["inputs"]["latent_image"] = ["2061", 4]
    return g


# ---------------------------------------------------------------- stills (Qwen-Image 2.1, up to 16 reference pictures)
STILL_MAX = 16
STILL_SIZES = {"wide": (1344, 768), "tall": (768, 1344), "square": (1024, 1024), "video": (1280, 704)}
STILL_FILES = {"unet": "qwen_image_2.1_int8_convrot.safetensors", "clip": "qwen3vl_8b_int8_convrot.safetensors",
               "vae": "qwen_image_2.1_vae_bf16.safetensors", "turbo": "qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors"}


def named_pictures(text):
    """The <Picture N> tags a hand-written still prompt points at (empty: it names none, so all pictures are used)."""
    return {m.group(0) for m in TAG_RE.finditer(str(text or "")) if m.group(1) == "Picture"}


def still_pictures(refs, one_each=False, only=None):
    """The pictures a still wires in, with their Director tags. one_each: only the first picture of each character
    (Qwen draws every picture of a character as its own copy: three of the dog gave two or three dogs).
    only: just these tags (the pictures the prompt names)."""
    pics = [r for r in tag_refs(refs, limit=False) if r["kind"] == "image" and (not only or r["tag"] in only)]
    # A photo that shows two of the character ("Two dogs are visible") is drawn as two of it: leave it out when the
    # character has another picture.
    crowded = [r for r in pics if not is_place(r) and several_seen(r.get("looks"))]
    for r in crowded:
        if any(p is not r and still_who(p) == still_who(r) and p not in crowded for p in pics):
            pics.remove(r)
    if one_each:
        seen, keep = set(), []
        for r in pics:
            who = still_who(r)
            if who and who in seen:
                continue
            seen.add(who)
            keep.append(r)
        pics = keep
    return pics[:STILL_MAX]


def still_prompt(text, refs, subjects="", one_each=False, only=None):
    """Director text -> a Qwen prompt: <Picture N> -> <imageN> (in the order the pictures are wired), <Subject K> -> its
    name with the pictures its line names, H3 markup -> plain words. Videos and sounds become words (Qwen sees no such)."""
    refs = tag_refs(refs, limit=False)
    pics = still_pictures(refs, one_each, only)
    to_img = {r["tag"]: f"<image{i}>" for i, r in enumerate(pics, 1)}
    kept = {still_who(r): to_img[r["tag"]] for r in pics if still_who(r)}
    for r in refs:                                   # a left-out picture of a character points at the one kept
        if r["kind"] == "image" and r["tag"] not in to_img and kept.get(still_who(r)):
            to_img[r["tag"]] = kept[still_who(r)]
    other = {r["tag"]: (f"the {r['role'].strip()}" if (r.get("role") or "").strip() else "it") for r in refs if r["tag"] not in to_img}
    names = subject_names(subjects)
    sub_tags = _subject_tags(subjects)
    t = str(text or "").replace("[reference generation]", "")
    t = re.sub(r"<d>\s*\[[^\]]*\]\s*(.*?)</d>", r'"\1"', t, flags=re.S)
    t = re.sub(r"\[Shot \d+\]\s*", "", t)
    t = re.sub(r"(^|\n|\s)At \d+:\d+(?:\.\d+)?,?\s*", r"\1", t)
    t = t.replace("fully_preserved -", "keep exactly:").replace("partially_preserved -", "keep the general look:")
    t = re.sub(r"([.!?])(?=<Subject)", r"\1 ", t)

    def subj(m):
        imgs = [to_img[x] for x in sorted(sub_tags.get(m.group(1), ()), key=lambda x: int(x.split()[-1][:-1])) if x in to_img]
        name = (m.group(2) or "").strip() or names.get(m.group(1)) or "the character"
        return f"{name} ({', '.join(imgs)})" if imgs else name
    t = re.sub(r"<Subject (\d+)>(?:\s*\(([^)<]+)\))?", subj, t)
    t = TAG_RE.sub(lambda m: to_img.get(m.group(0)) or other.get(m.group(0), ""), t)
    t = re.sub(r"[ \t]+", " ", t).strip()
    if "\nReference images:" in t:                   # already explained (a prompt made here, sent again)
        return t
    # A name in the text points at its picture where it first appears: "Biscuit (<image2>)". Without it Qwen read
    # "the Wookiee and Biscuit" as two people and added a man next to the dog.
    by_who = {still_who(r): r for r in pics if still_who(r)}
    for who, img in kept.items():
        if img in t:                                 # the writer already points at it: no second tag
            continue
        # the label may say "Dog" while the prompt says "biscuit": try the names in the role and labels too
        for nm in [who, prompt_name(by_who.get(who, {}), t)]:
            m = nm and re.search(r"(?<![\w<])" + re.escape(nm) + r"(?:'s)?(?![\w>])", t, flags=re.I)
            if m:
                # a pet with a person's name: say what it is right there, where it weighs most ("biscuit, a dog")
                kind = character_kind([by_who[who]], nm) if who in by_who else ""
                said = kind and re.match(r"[\s,]*(the|an?)\s+(\w+\s+){0,3}?" + re.escape(kind), t[m.end():m.end() + 60],
                                         re.I)
                tie = f", {an(kind)} ({img})," if kind and not said else f" ({img})"
                t = t[:m.end()] + tie + t[m.end():]
                break
    # Say which picture is which. Pictures of the same character (by the first label, else the role's first name word)
    # go in one line: Qwen otherwise draws each reference picture as its own copy of the character.
    groups = {}
    for r in [x for x in refs if x["kind"] == "image" and x["tag"] in to_img]:
        groups.setdefault(still_who(r) or r["tag"], []).append(r)
    cast = []
    for who, rs in groups.items():
        imgs = sorted(dict.fromkeys(to_img[r["tag"]] for r in rs), key=lambda x: int(re.sub(r"\D", "", x)))
        name = who if not who.startswith("<") else "the same character"
        wired = [r for r in rs if r["tag"] in {p["tag"] for p in pics}] or rs
        # the note to quote: one that sees only this character ("Two dogs are visible" gave a second dog)
        kept_r = next((r for r in wired if not several_seen(r.get("looks"))), wired[0])
        if not is_place(kept_r):                     # and one that still says something once pose and floor are gone
            kept_r = next((r for r in wired if not several_seen(r.get("looks")) and appearance_only(r.get("looks"))),
                          kept_r)
        place = is_place(kept_r)
        if not place:                                # the name the prompt itself uses: "Biscuit", not the label's "Dog"
            name = prompt_name(kept_r, t) or name
        kind = "" if place else character_kind(rs, name)
        # what the writer saw in the picture (kept on the reference): the colours and markings Qwen must match. For a
        # character only its look: a pose or floor in the note ("walking towards the viewer") is drawn as a second copy.
        seen = (kept_r.get("looks") or "").strip().rstrip(".")
        seen = seen if place else appearance_only(seen)
        seen = f" ({seen})" if seen else ""
        once = f": take only {name}'s look from it, not its pose, place or background; draw {name} once"
        if kind:
            # a pet with a person's name in clothes ("biscuit in a Han Solo costume") was drawn as a man, the pet beside
            name_is = f"{name}, {an(kind)}"
            once += f", as {an(kind)}" + (f"; the {kind} itself wears the clothes"
                                         if CLOTHES.search(t) and kind not in _PERSON else "")
        else:
            name_is = name
        if len(imgs) > 1:
            cast.append(f"{', '.join(imgs[:-1])} and {imgs[-1]} all show {name_is}{seen}, from different views"
                        + once.replace("from it, not its", "from them, not their"))
        elif place:
            role = (kept_r.get("role") or "").strip()
            cast.append(f"{imgs[0]} is the place{f' ({role})' if role and not seen else ''}{seen}")
        else:
            role = (kept_r.get("role") or "").strip()
            what = seen or (f" ({role})" if role and role.lower() != name.lower() else "")
            cast.append(f"{imgs[0]} is {name_is}{what}{once}")
    return t + (f"\nReference images: {'; '.join(cast)}." if cast else "")


_SPECIES = ("dog", "puppy", "cat", "kitten", "horse", "pony", "rabbit", "bunny", "bird", "parrot", "hamster",
            "guinea pig", "ferret", "goat", "pig", "cow", "fox", "lizard", "turtle", "monkey", "squirrel", "chipmunk",
            "mouse", "rat", "raccoon", "bear", "owl", "duck", "chicken", "goose", "frog", "snake", "deer", "sheep",
            "lamb", "otter", "hedgehog", "penguin", "tiger", "lion", "wolf", "elephant", "giraffe", "crow", "pigeon",
            "gecko", "iguana", "dragon", "robot", "alien")
_PERSON = ("man", "woman", "boy", "girl", "person", "kid", "child", "guy", "lady", "baby", "teen", "teenager")


def an(word):
    """'a dog', 'an owl'."""
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def character_kind(rs, name):
    """What a named character is, to say next to its name: 'dog' for Biscuit labelled 'Dog'. From a known animal word
    in its labels, role or note, else its label when the prompt calls it something else ('Nutty' labelled 'Squirrel',
    'Maria' labelled 'Woman'). '' when the name is all there is (a person labelled 'Biscuit')."""
    k = species(rs)
    if not k:
        head = still_who(rs[0]) if rs else ""
        k = head.lower() if head and not head.startswith("<") else ""
    return "" if not k or k == (name or "").lower() else k
_SPECIES_RE = re.compile(r"\b(" + "|".join(_SPECIES) + r")s?\b", re.I)
CLOTHES = re.compile(r"\b(cloth(es|ing)|costume|outfit|dressed|wear(s|ing)?|shirt|vest|jacket|coat|pants|trousers|"
                     r"hat|uniform|suit|dress|boots|cape|armou?r)\b", re.I)
_SEVERAL = re.compile(r"\b(two|three|four|several|multiple|both|a pair of)\s+(\w+\s+){0,2}?(dogs|cats|puppies|kittens|"
                      r"animals|people|men|women|persons|figures|characters|creatures|pets)\b|\b(a|the)\s+second\b|"
                      r"\banother\b", re.I)


def several_seen(looks):
    """True when a picture's note sees more than one of its subject: 'Two dogs are visible', 'A second, larger dog'."""
    return bool(_SEVERAL.search(looks or ""))


def species(rs):
    """The animal a character is ('dog'), from its labels, role or note: '' for a person or a creature like a Wookiee."""
    for r in rs:
        for src in ((r.get("labels") or "").split(",")[0], r.get("role") or ""):
            m = _SPECIES_RE.search(src)
            if m:
                return m.group(1).lower()
    for r in rs:
        m = _SPECIES_RE.search(appearance_only(r.get("looks") or "")[:80])
        if m:
            return m.group(1).lower()
    return ""


_PLACE = re.compile(r"\b(bar|cantina|tavern|room|interior|exterior|planet|landscape|street|city|forest|desert|"
                    r"beach|crowd|patrons|establishment|place|scene|freighter|spaceship|ship|station|hangar)\b", re.I)


def is_place(r):
    """A picture of a place (or a crowd), not of one character: judged by its label, role, then what was seen."""
    head = (r.get("labels") or "").split(",")[0] + " " + (r.get("role") or "")
    if _PLACE.search(head):
        return True
    return bool(re.match(r"\s*(the|an?)\s+(\w+\s+){0,4}(interior|exterior|landscape)\b", r.get("looks") or "", re.I))


def prompt_name(r, text):
    """The character's name as the prompt writes it: a capitalised word of its role or labels found in the text."""
    words = re.findall(r"\b[A-Z][\w-]+", (r.get("role") or "") + " " + (r.get("labels") or ""))
    for w in dict.fromkeys(x.replace("'s", "") for x in words):
        if w.lower() not in ("the", "a", "an") and re.search(r"\b" + re.escape(w) + r"\b", text, re.I):
            return w
    return ""


def appearance_only(looks):
    """A character note without the reference photo's pose, framing, floor or background: Qwen draws those as a
    second copy of the character. 'A small dog with black fur, is captured mid-stride, walking towards the viewer.
    An indoor setting with hardwood flooring.' -> 'A small dog with black fur'."""
    keep = []
    for s in re.split(r"(?<=[.!?;])\s+", looks or ""):
        place = r"\b(background|setting|set against|floor(ing)?|backdrop|indoors?|outdoors?|room|wall|rug|carpet|doorway)\b"
        if re.search(place, s, re.I):
            # keep the clauses that describe the character; drop the ones about where the photo was taken
            parts = [p for p in re.split(r",\s*|\s+(?=(?:on|in|against|near|by|at)\s)", s) if p.strip()]
            s = ", ".join(p for p in parts if not re.search(place, p, re.I))
            if not s or not re.match(r"\s*(an?|the|one)\s", s, re.I):   # what is left no longer names the character
                continue
        # a note that sees two: keep the first one only ("Two dogs are visible: one small terrier mix ..." ->
        # "small terrier mix ..."; "A second, larger dog ..." goes)
        s = re.sub(r"^.*?\b(?:two|three|several|multiple)\b[^:]*:\s*(?:one\s+)?", "", s, flags=re.I)
        if several_seen(s):
            continue
        s = re.sub(r",?\s*\b(?:is|are)\s+(?:positioned|placed|located)\b[^,.;]*", "", s, flags=re.I)
        s = re.sub(r",?\s*\b(?:is|are)\s+(?:captured|shown|seen|pictured|photographed|framed)\b[^,.;]*", "", s, flags=re.I)
        s = re.sub(r",?\s*\b(?:walking|sitting|standing|lying|running|looking|facing|perched|posing)\b[^,.;]*", "", s,
                   flags=re.I)
        s = s.strip(" ,;.")
        s = re.sub(r"\s+(?:is|are|and|appears? to be|seems? to be)$", "", s, flags=re.I)   # "The Wookiee is" (pose cut)
        if len(s.split()) >= 3 and not re.fullmatch(r"(the|an?)\s+\w+", s, re.I):
            keep.append(s)
    return ". ".join(keep)


def still_who(r):
    """Who a reference picture shows, as one name: 'Biscuit' from labels 'Biscuit, side' or role "Biscuit's sitting pose"."""
    src = (r.get("labels") or "").split(",")[0].strip() or (r.get("role") or "").strip()
    words = [w for w in re.findall(r"[A-Za-z0-9-]+", src.replace("'s", " ").replace("â€™s", " "))
             if w.lower() not in ("the", "a", "an", "his", "her", "their", "its", "my", "our")]
    return words[0][:1].upper() + words[0][1:] if words else ""


def one_moment(text):
    """Keep one instant of a video description: drop sentences that move on in time or move the camera, and cut a
    sentence at its first sequence word ('..., then he sits' -> '...'). Never returns empty if text had a sentence."""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text or "") if s.strip()]
    keep = []
    for s in sents:
        if not still_story(s):
            keep.append(s)
        elif not keep:          # the opening sentence itself moves on: keep its start
            cut = re.split(r",?\s*\b(then|after|before|suddenly|followed (closely )?by|as (they|he|she|it))\b", s,
                           maxsplit=1, flags=re.I)[0].strip(" ,;")
            if cut:
                keep.append(cut.rstrip(".") + ".")
    return " ".join(keep)


def still_from_clip(sections, refs, one_each=True):
    """A first-frame prompt from a clip (or a one-shot take): the opening instant of its first shot, with the cast.
    The clip's summary is left out: it tells the whole clip, and the image model would draw every event in it."""
    shot = str(sections.get("shot") or "")
    first = re.split(r"\[Shot 2\]", shot)[0]
    style = first.split("[Shot 1]")[0].strip() if "[Shot 1]" in first else ""
    first = first.split("[Shot 1]")[-1]
    first = re.split(r"(?<=[.!?])\s+(?=At \d+:\d+)", first)[0].strip()  # the opening moment of shot 1 only
    first = re.sub(r"^At \d+:\d+(\.\d+)?,?\s*", "", first)
    text = " ".join(x for x in [style.replace("target video", "image"), "A single still picture: one frozen instant.",
                                one_moment(first),
                                "Keep every character's face, body, coat and markings exactly as in their reference images."]
                    if x.strip())
    return still_prompt(text, refs, sections.get("subjects", ""), one_each)


def build_still_graph(comfy, refs, prompt, shape="wide", fast=True, seed=None, prefix="director/still", cache=None,
                      one_each=False, only=None):
    """Qwen-Image 2.1 text-to-image with up to 16 reference pictures (ComfyUI's native nodes). fast: the turbo LoRA at 8
    steps (~15 s on the 12 GB card) instead of 25 steps (~40 s)."""
    cache = {} if cache is None else cache
    w, h = STILL_SIZES.get(shape, STILL_SIZES["wide"])
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": STILL_FILES["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": STILL_FILES["clip"], "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": STILL_FILES["vae"]}},
        "5": {"class_type": "TextEncodeQwenImage21", "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": prompt,
                                                                "negative_prompt": "", "resolution": 1024}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "7": {"class_type": "QwenImage21Cache", "inputs": {"model": ["4" if fast else "1", 0], "device": "auto", "dtype": "default"}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["7", 0], "positive": ["5", 0], "negative": ["5", 1],
                                                   "latent_image": ["6", 0],
                                                   "seed": int(seed) if str(seed).strip().isdigit() else random.randint(1, 2**31 - 1),
                                                   "steps": 8 if fast else 25, "cfg": 1.0, "sampler_name": "euler",
                                                   "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": prefix}},
    }
    if fast:
        g["4"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": STILL_FILES["turbo"],
                                                                  "strength_model": 1.0}}
    pics = still_pictures(refs, one_each, only)
    for i, r in enumerate(pics, 1):
        p = pathlib.Path(r["path"]).resolve()
        if str(p) not in cache:
            cache[str(p)] = comfy.upload(p)
        g[str(200 + i)] = {"class_type": "LoadImage", "inputs": {"image": cache[str(p)]},
                           "_meta": {"title": f"<image{i}> {r.get('role', '')}".strip()}}
        g["5"]["inputs"][f"images.image_{i}"] = [str(200 + i), 0]
    return g


STILL_SYSTEM = """You write prompts for Qwen-Image 2.1, an image model that makes one photorealistic picture from a text
prompt plus reference pictures. You get the user's idea and their reference pictures, each with a tag like <Picture 3>.
Return ONLY JSON: {"moment": "...", "prompt": "...", "uses": ["<Picture 1>", "<Picture 3>"], "roles": {"<tag>": "short role"},
 "labels": {"<tag>": "who or what it shows, the view, e.g. Biscuit, side, full body"}, "notes": "one sentence"}
FIRST choose the moment. A still shows ONE instant, like a single frame paused from a film. If the idea tells a story
or several events (they land, walk in, sit down, a fight starts...), pick the ONE instant that best sums it up (or the
one the user asks for) and put it in "moment" in one sentence. Leave every other event out of the prompt entirely:
an image model draws each event you mention, so two events mean each character is drawn twice.
How to write the prompt (60-160 words, one paragraph, plain English, present tense, only that one instant):
- Point at each reference by its tag the first time its subject appears: "Biscuit, the small dog from <Picture 3>, ...".
  Only the pictures the prompt names are sent to the image model, so name every one you want, and name nothing else.
- Use ONE picture per character or place: the one that best shows it for this picture (the view, the pose, the face).
  Several pictures of the same character make the image model draw that character several times.
- Say exactly who is in the picture and how many ("one Wookiee and one small dog, nobody else"). Never add people,
  animals or characters that are not in the idea.
- Say what each named character IS right after its name, the first time: "Biscuit, a small terrier dog", "Nutty, a red
  squirrel", "Maria, a woman in her thirties". A bare name reads as a person, and the image model then draws a person.
- Clothes and costumes: list each piece and who wears it ("the squirrel wears a tiny black vest and a white shirt sized
  for it"). Never describe a costume by a famous character, actor or film ("like Han Solo"): the image model draws
  that person instead. An animal in clothes stays that animal.
- Only the place in the place picture: don't name other locations the idea mentions (a ship, a planet) as well.
- Describe each character's look in concrete words you can see in its picture: species or kind, colours of coat, fur,
  face, markings, clothes and accessories. Getting a face colour or marking wrong is the most common failure, so name
  them (e.g. "tan face and eyebrows, black back, white chest").
- Then the place, each character's pose and where it is in the frame, what it does at this one moment, the camera
  (shot size, angle, lens feel) and the light. Each character appears exactly once, in one place and one pose.
  Never use sequence words (then, after, before, suddenly, finally, as they move, follows them into), quoted
  dialogue, sound or camera moves.
- End with: "Keep each character's face, body and markings exactly as in its reference picture."
"uses" lists the tags the prompt names. roles and labels: for every picture, what it shows (keep any the user gave)."""


def write_still(comfy, idea, refs, model=None, style=None):
    """Free ComfyUI, load the language model, write a Qwen still prompt from the idea and the pictures, unload it."""
    import styles
    model = model or writer("write")
    pics = [r for r in tag_refs(refs, limit=False) if r["kind"] == "image"]
    if not pics:
        raise ValueError("Add at least one reference picture first")
    system = STILL_SYSTEM + LOOKS_RULE + styles.guide(style)
    data, took = _lm_json(comfy, model, system, _ref_content(idea, pics, "still"), 2600)
    prompt = re.sub(r"<image(\d+)>", r"<Picture \1>", str(data.get("prompt") or "")).strip()
    if not prompt:
        raise RuntimeError("The language model wrote no prompt; try again.")
    story = still_story(prompt)
    if story:                   # small models copy a story through: one more go, told exactly what to drop
        moment = str(data.get("moment") or "").strip()
        again = (f"{idea}\n\nYour last prompt still told a sequence ({', '.join(story)}), so the image model would draw "
                 f"each character more than once. Rewrite it as ONE instant only"
                 + (f": {moment}" if moment else "") + ". Leave every other event out, and keep naming each "
                 "character's and place's picture by its tag.\nLast prompt: " + prompt)
        data2, took2 = _lm_json(comfy, model, system, _ref_content(again, pics, "still"), 2600)
        took += took2
        p2 = re.sub(r"<image(\d+)>", r"<Picture \1>", str(data2.get("prompt") or "")).strip()
        if p2 and len(still_story(p2)) < len(story) and (named_pictures(p2) or not named_pictures(prompt)):
            data = {**data, **{k: v for k, v in data2.items() if v}}
            prompt, story = p2, still_story(p2)
    return {"prompt": prompt, "uses": sorted(named_pictures(prompt), key=lambda t: int(t.split()[-1][:-1])),
            "moment": str(data.get("moment") or "").strip(), "story": story,
            "notes": str(data.get("notes") or "").strip(), "roles": _roles(data, pics), "labels": _labels(data, pics),
            "looks": _looks(data, pics),
            "model": model, "seconds": took}


_STORY = [(r"\b(then|afterwards?|before|suddenly|finally|meanwhile|later)\b", "sequence words"),
          (r"\b(after|while|as) (they|he|she|it)\b|\bfollows? (them|him|her)\b|\bfollowed (closely )?by\b", "sequence words"),
          (r"\b(enters?|exits?|walks? into|arrives?|leaves|approach(es)?|stands? up|sits? down|throws?)\b", "several actions"),
          (r"\"[^\"]{3,}\"|â€œ[^â€]{3,}â€", "dialogue"),
          (r"\b(camera (follows|pans|tracks|moves)|cut to)\b", "camera moves")]


def still_story(text):
    """What makes a still prompt tell a story instead of one moment: Qwen draws every event, so characters double.
    One action verb is fine (a moment can be someone sitting down); two or more of them, or any sequence word, is not."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    found = []
    for pat, why in _STORY:
        n = len(re.findall(pat, text, flags=re.I))
        if n and (why != "several actions" or n >= 2) and why not in found:
            found.append(why)
    return found


LABEL_SYSTEM = """You label a user's reference files for a video and image tool. Each reference has a tag such as
<Picture 3>, <Video 1> or <Audio 2>. Return ONLY JSON:
{"looks": {...}, "roles": {"<tag>": "short role, e.g. Biscuit sitting / The bar / Wookiee voice"},
 "labels": {"<tag>": "name, view, pose, e.g. Biscuit, side, full body"}}
Labels drive which picture each clip and still uses, so:
- Start every label with the NAME of the character or place it shows, and use exactly the SAME name on every
  reference of that character or place (take it from the user's role when one is given: "Biscuit's sitting
  appearance" -> "Biscuit"; "Wookie's body" -> "Wookie"). Places: a short name ("the bar", "the planet").
  The name in the user's role IS the main subject of that picture, whatever it is: in "Biscuit walking", Biscuit is the
  walking dog in the picture, not a person beside it. Never swap that name for a description like "the dog".
- Then the view: front, side, back, close-up or full body; then a notable pose (sitting, walking) if any.
- Sounds: the name, then voice / music / sound effect. Videos: the name, then what motion it shows.
Give a role and a label for EVERY tag. Keep roles the user gave exactly as given."""


def label_refs(comfy, refs, model=None):
    """Free ComfyUI, load the language model, suggest roles, labels and what each picture shows, unload it."""
    model = model or writer("label")
    refs = tag_refs(refs, limit=False)
    if not refs:
        raise ValueError("Add some references first")
    data, took = _lm_json(comfy, model, LABEL_SYSTEM + LOOKS_RULE,
                          _ref_content("(no idea needed: only label the references)", refs), 2400)
    labels = _labels(data, refs)
    for r in refs:              # the user's role names who it shows: the label starts with that name, so the pictures
        who = still_who({"role": r.get("role") or ""}) if (r.get("role") or "").strip() else ""   # of one character group
        lab = labels.get(r["tag"], "")
        if who and lab and not (r.get("labels") or "").strip():
            lab = lab.split(";")[0].strip()     # the role names one subject: drop "; Small dog, near Biscuit" extras
            first, _, rest = lab.partition(",")
            if first.strip().lower() not in r["role"].lower():     # "The dog" for "Biscuit walking"; keep "The masked scoundrel"
                lab = f"{who},{rest}" if rest.strip() else who
            labels[r["tag"]] = lab
    return {"roles": _roles(data, refs), "labels": labels, "looks": _looks(data, refs),
            "model": model, "seconds": took}


def minutes_for(size, seconds, video_ref=False):
    # measured Dec 7 on CUDA 13 (models already loaded), per 141 frames: preview ~1.5 min with pictures and sounds,
    # ~4 min with a motion video reference; full size ~6 min with a video reference.
    per = {"preview": (1.6, 4.0), "full": (3.2, 6.5)}["preview" if size == "preview" else "full"][bool(video_ref)]
    return round(per * snap_length(seconds) / 141, 1)
