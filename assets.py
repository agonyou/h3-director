"""The asset library: what is known about each uploaded file, kept with the file instead of inside one draft.

A picture's role, labels and "details seen" were typed (or suggested) in a draft and lived only there: a new draft, an
older take being fixed, or another person using the same picture started blank. Here they are stored once per file
(assets.json, keyed by the file's path relative to the app) and filled into any reference that leaves them empty.
What the user types in a draft always wins over the library; the library only fills gaps.
"""
import json
import os
import pathlib
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent
LIBRARY = ROOT / "assets.json"
FIELDS = ("role", "labels", "looks")
_lock = threading.Lock()
_cache = {"mtime": None, "path": None, "data": {}}


def key(p):
    """The file's library key: its path relative to the app, forward slashes, lower case on Windows."""
    p = pathlib.Path(str(p))
    try:
        p = (ROOT / p).resolve().relative_to(ROOT)
    except (ValueError, OSError):
        pass
    return os.path.normcase(str(p)).replace("\\", "/")


def load():
    path = LIBRARY
    try:
        m = path.stat().st_mtime
    except OSError:
        return {}
    if _cache["mtime"] != m or _cache["path"] != path:
        try:
            data = json.loads(path.read_text(encoding="utf8"))
        except (OSError, ValueError):
            data = {}
        _cache.update(mtime=m, path=path, data=data if isinstance(data, dict) else {})
    return _cache["data"]


def _save(data):
    tmp = LIBRARY.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf8")
    os.replace(tmp, LIBRARY)
    try:                                 # two saves inside one clock tick share a time stamp: never trust it to tell them apart
        _cache.update(mtime=LIBRARY.stat().st_mtime, path=LIBRARY, data=data)
    except OSError:
        _cache.update(mtime=None, path=None, data={})


def _by(cur, owner):
    """Whose file an entry is. Set once: "by" decides who may open the file, so describing someone else's picture
    (in a draft, or at the PC) must never hand it over. "drafts" marks an entry read from old drafts: nobody's yet."""
    have = cur.get("by") or ""
    return have if have and have != "drafts" else (owner or have)


def remember(refs, owner="", overwrite=True):
    """Store what these references say about their files. overwrite=False only fills fields the library lacks
    (used when reading old drafts and runs, so newer knowledge is not replaced by older)."""
    changed = 0
    with _lock:
        data = dict(load())
        for r in refs or []:
            if not r.get("path"):
                continue
            vals = {f: str(r.get(f) or "").strip() for f in FIELDS}
            if not any(vals.values()):
                continue
            k = key(r["path"])
            cur = dict(data.get(k) or {})
            new = dict(cur)
            for f, v in vals.items():
                if v and (overwrite or not cur.get(f)):
                    new[f] = v
            if r.get("kind"):
                new["kind"] = r["kind"]
            if new != cur:
                new.update(updated=time.strftime("%Y-%m-%d %H:%M:%S"), by=_by(cur, owner))
                data[k] = new
                changed += 1
        if changed:
            _save(data)
    return changed


def update(path, owner="", **vals):
    """Set fields of one file's entry (made if missing): the Reference Studio's version family (root, how, vname, run,
    made) next to the role and labels. A value of None removes the field."""
    with _lock:
        data = dict(load())
        k = key(path)
        new = dict(data.get(k) or {})
        for f, v in vals.items():
            if v is None:
                new.pop(f, None)
            else:
                new[f] = v
        new.update(updated=time.strftime("%Y-%m-%d %H:%M:%S"), by=_by(new, owner))
        data[k] = new
        _save(data)
    return new


def remove(path):
    """Forget a file's entry; returns what was known."""
    with _lock:
        data = dict(load())
        gone = data.pop(key(path), None)
        if gone is not None:
            _save(data)
    return gone


def fill(r):
    """A reference with its empty role, labels and details seen filled from the library (typed values win)."""
    if not r.get("path") or all(str(r.get(f) or "").strip() for f in FIELDS):
        return r
    known = load().get(key(r["path"]))
    if not known:
        return r
    return {**r, **{f: known[f] for f in FIELDS if known.get(f) and not str(r.get(f) or "").strip()}}


def backfill():
    """Build the library from every saved draft and run, newest first, so the latest wording of each file wins."""
    found = []
    for f in (ROOT / "drafts").rglob("*.json") if (ROOT / "drafts").exists() else []:
        try:
            d = json.loads(f.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        owner = f.parent.name if f.name == "current.json" else f.parent.parent.name
        found.append((f.stat().st_mtime, owner, (d.get("refs") or []) if isinstance(d, dict) else []))
    for f in (ROOT / "runs").glob("*/run.json") if (ROOT / "runs").exists() else []:
        try:
            rec = json.loads(f.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        refs = ((rec.get("still") or {}).get("refs") or []) + ((rec.get("director") or {}).get("refs") or [])
        found.append((f.stat().st_mtime, rec.get("owner", ""), refs))
    n = 0
    for _, owner, refs in sorted(found, key=lambda x: -x[0]):
        n += remember(refs, owner, overwrite=False)
    return n
