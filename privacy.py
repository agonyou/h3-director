"""Who may see which file, and passcodes for names.

Each person sees their own pictures and runs, what a published version uses, and what their own open draft holds.
Things from before there were names belong to the Director's owner (the reviewers). A name can carry a passcode:
without it, a device that claims the name is treated as nobody.
"""
import hashlib
import hmac
import json
import pathlib
import re
import secrets
import threading
import time

import assets


def cr():
    import comfy_runner
    return comfy_runner


_lock = threading.Lock()
_owners = {}                 # run id -> owner key (a run's owner never changes)
_shared = {}                 # who -> (time, upload keys, run ids)


# ---------------------------------------------------------------- what is shared with a person
def names_in(text):
    """The uploads (as library keys) and run ids named anywhere in this JSON text."""
    ups, runs = set(), set()
    for m in re.finditer(r'(uploads|runs)/([^"/]+)(?:/[^"]*)?', text.replace("\\\\", "/").replace("\\/", "/"), re.I):
        if m.group(1).lower() == "runs":
            runs.add(m.group(2))
        else:
            ups.add("uploads/" + m.group(2).lower())
    return ups, runs


def _seen_file(who):
    return cr().DRAFTS / "people" / re.sub(r"[^\w-]+", "_", cr().name_key(who)) / "seen.json"


def _draft_names(current):
    """What a person's open draft shares with them (and, once complete, with the reviewers): the names the server
    wrote beside it in seen.json when the draft was saved. A draft from before that file existed: every name in it."""
    try:
        seen = json.loads((current.parent / "seen.json").read_text(encoding="utf8"))
        return set(seen.get("uploads") or []), set(seen.get("runs") or [])
    except (OSError, ValueError, AttributeError):
        pass
    try:
        return names_in(current.read_text(encoding="utf8"))
    except OSError:
        return set(), set()


def draft_saved(draft, who):
    """Call BEFORE a person's draft is saved. A draft shares what it names with its owner, so a name only counts if
    they could already see that file or run, or the draft they had saved shared it already. Without this, typing
    someone else's upload into your own draft would open it. Returns what to hand to keep_seen() after the save."""
    c = cr()
    if not c.name_key(who):
        return None
    had_u, had_r = _draft_names(c.DRAFTS / "people" / re.sub(r"[^\w-]+", "_", c.name_key(who)) / "current.json")
    ups, runs = names_in(json.dumps(draft))
    return {"uploads": sorted(u for u in ups if u in had_u or can_see(c.UPLOADS / u.split("/", 1)[1], who)),
            "runs": sorted(r for r in runs if r in had_r or can_see_run(r, who))}


def keep_seen(seen, who):
    if seen is None:
        return
    f = _seen_file(who)
    with _lock:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(seen), encoding="utf8")
        tmp.replace(f)
    _shared.pop(cr().name_key(who), None)


def _found(files, drafts=()):
    """The uploads (as library keys) and run ids named anywhere in these JSON files, and shared by these drafts."""
    ups, runs = set(), set()
    for f in files:
        try:
            u, r = names_in(f.read_text(encoding="utf8"))
        except OSError:
            continue
        ups |= u
        runs |= r
    for f in drafts:
        u, r = _draft_names(f)
        ups |= u
        runs |= r
    return ups, runs


def shared(who):
    """What `who` may see that is not theirs: everything a published version names, what their own draft holds,
    and for a reviewer the drafts waiting for review."""
    c = cr()
    who = c.name_key(who)
    hit = _shared.get(who)
    if hit and time.time() - hit[0] < 5:
        return hit[1], hit[2]
    files = list(c.published_dir().glob("*.json")) if c.published_dir().exists() else []
    people = c.DRAFTS / "people"
    drafts = []
    if who:
        mine = people / re.sub(r"[^\w-]+", "_", who) / "current.json"
        if mine.is_file():
            drafts.append(mine)
    if c.is_reviewer(who) and people.exists():
        for f in people.glob("*/current.json"):
            try:
                if json.loads(f.read_text(encoding="utf8")).get("status") == "complete":
                    drafts.append(f)
            except (OSError, ValueError):
                pass
    ups, runs = _found(files, drafts)
    _shared[who] = (time.time(), ups, runs)
    return ups, runs


def forget_shared():
    _shared.clear()


# ---------------------------------------------------------------- runs
def run_owner(rid):
    c = cr()
    if rid in _owners:
        return _owners[rid]
    f = c.RUNS / rid / "run.json"
    if not f.is_file():
        f = next(iter((c.RUNS / "_trash").glob(f"*/{rid}/run.json")), f) if (c.RUNS / "_trash").exists() else f
    try:
        rec = json.loads(f.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return ""
    owner = c.name_key(rec.get("owner") or "")
    if not owner and isinstance(rec.get("film"), str) and rec["film"] != rid:     # a clip of a film: the film's owner
        owner = run_owner(rec["film"])
    _owners[rid] = owner
    return owner


def can_see_run(rid, who):
    c = cr()
    who = c.name_key(who)
    rid = pathlib.Path(str(rid)).name
    owner = run_owner(rid)
    if who and owner == who:
        return True
    if rid in shared(who)[1]:
        return True
    return not owner and c.is_reviewer(who)


def upload_owner(path):
    c = cr()
    by = c.name_key((assets.load().get(assets.key(path)) or {}).get("by") or "")
    return "" if by == "drafts" else by          # "drafts": filled in from old drafts, nobody's in particular


def can_see(path, who):
    """May `who` open this file (inside runs/ or uploads/)?"""
    c = cr()
    who = c.name_key(who)
    p = pathlib.Path(str(path))
    p = (p if p.is_absolute() else c.ROOT / p).resolve()
    try:
        parts = p.relative_to(c.RUNS.resolve()).parts
        if not parts:
            return False
        return can_see_run(parts[2] if parts[0] == "_trash" and len(parts) > 2 else parts[0], who)
    except ValueError:
        pass
    try:
        rel = p.relative_to(c.UPLOADS.resolve())
    except ValueError:
        return False
    owner = upload_owner(p)
    if who and owner == who:
        return True
    if "uploads/" + rel.parts[-1].lower() in shared(who)[0]:
        return True
    return not owner and c.is_reviewer(who)


def may_change(path, who, at_pc=False):
    """May `who` rename, relabel, regroup or delete this file? Seeing it is not enough (everyone sees a published
    picture): its owner may, a reviewer may for one nobody owns, and so may anyone at the PC."""
    if at_pc:
        return True
    c = cr()
    who = c.name_key(who)
    p = pathlib.Path(str(path))
    p = (p if p.is_absolute() else c.ROOT / p).resolve()
    try:
        parts = p.relative_to(c.RUNS.resolve()).parts
        owner = run_owner(parts[2] if parts and parts[0] == "_trash" and len(parts) > 2 else parts[0]) if parts else ""
    except ValueError:
        if not p.is_relative_to(c.UPLOADS.resolve()):
            return False
        owner = upload_owner(p)
    if owner:
        return bool(who) and owner == who
    return c.is_reviewer(who)


# ---------------------------------------------------------------- a passcode for a name
def _file(name):
    c = cr()
    return c.DRAFTS / "people" / re.sub(r"[^\w-]+", "_", c.name_key(name)) / "lock.json"


def _read(name):
    try:
        return json.loads(_file(name).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None


def locked(name):
    return bool(cr().clean_name(name)) and _read(name) is not None


def locked_names(names):
    return [n for n in names if locked(n)]


def _secret():
    try:
        return (cr().ROOT / ".director_password").read_bytes()
    except OSError:
        return b"director"


def _hash(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", str(pin).encode("utf8"), bytes.fromhex(salt), 120_000).hex()


def key_for(name):
    """What a device keeps after the passcode was typed once; a new passcode makes every old key useless."""
    rec = _read(name)
    if not rec:
        return ""
    return hmac.new(_secret(), f"{cr().name_key(name)}:{rec['salt']}".encode("utf8"), "sha256").hexdigest()


def key_ok(name, key):
    want = key_for(name)
    return bool(want) and hmac.compare_digest(want, str(key or ""))


def check(name, pin):
    """The device key for this name, when the passcode is right; else ''."""
    rec = _read(name)
    if rec and hmac.compare_digest(rec["hash"], _hash(pin, rec["salt"])):
        return key_for(name)
    return ""


def set_pin(name, pin):
    """Set, change or (with '') remove the passcode of a name. Returns the new device key ('' when removed)."""
    c = cr()
    if not c.clean_name(name):
        raise ValueError("Pick your name first")
    pin = str(pin or "")
    with _lock:
        if not pin:
            _file(name).unlink(missing_ok=True)
            return ""
        if len(pin) < 4:
            raise ValueError("A passcode needs at least 4 characters")
        c.draft_dir(name)
        salt = secrets.token_hex(16)
        _file(name).write_text(json.dumps({"salt": salt, "hash": _hash(pin, salt), "set": time.time()}), encoding="utf8")
    return key_for(name)
