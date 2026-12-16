"""Is anything this PC runs behind its source, and bringing it up to date safely.
Watched: ComfyUI and the node packs (git), node packs installed as plain files, and the language models in LM Studio
(Hugging Face). The daily check only looks. An update happens only when asked for (Update now), and goes:
update -> restart ComfyUI (for nodes) -> the test set -> if a test fails, straight back to what was there before.
An update that passed can still be rolled back by hand. What goes out is the public address of each repository,
nothing about this PC or its people. State: updates.json next to this file."""
import calendar
import hashlib
import json
import pathlib
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
STATE = ROOT / "updates.json"
EVERY = 24 * 3600
LMS_MODELS = pathlib.Path.home() / ".lmstudio" / "models"
# node packs copied in as files (no git folder): where they came from, and the commit that was installed
PLAIN = {"ComfyUI-MiniMaxH3-Accelerator": ("https://github.com/skolastick/ComfyUI-MiniMaxH3-Accelerator", "9ced63c")}
# LM Studio's own name for a model folder, for the models the Director writes with (they get a writing test)
LMS_IDS = {"lmstudio-community/gemma-4-E4B-it-GGUF": "google/gemma-4-e4b",
           "lmstudio-community/Qwen4-35B-A3B-GGUF": "qwen/qwen4-35b-a3b"}
_lock = threading.Lock()          # one check at a time
_job_lock = threading.Lock()      # one update or rollback at a time
_state_lock = threading.RLock()


# ---------------------------------------------------------------- state
def load():
    try:
        s = json.loads(STATE.read_text(encoding="utf8"))
    except (OSError, ValueError):
        s = {}
    return {"checked_at": 0, "items": [], "failed": [], "snoozed": {}, "history": [], "job": None, **s}


def _save(**changes):
    with _state_lock:
        s = {**load(), **changes}
        STATE.write_text(json.dumps(s, indent=1), encoding="utf8")
        return s


# ---------------------------------------------------------------- looking
def _git(*args, cwd=None, timeout=40):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf8", errors="replace")
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[-200:] or "git failed")
    return p.stdout.strip()


def remote_head(url, cwd=None):
    """The newest commit of a repository's default branch, without fetching anything."""
    out = _git("ls-remote", url, "HEAD", cwd=cwd)
    return out.split()[0] if out else ""


def check_git(folder):
    """One git checkout: behind when the source's newest commit is not in it."""
    folder = pathlib.Path(folder)
    url = _git("remote", "get-url", "origin", cwd=folder)
    here = _git("rev-parse", "HEAD", cwd=folder)
    latest = remote_head("origin", cwd=folder)
    has = subprocess.run(["git", "merge-base", "--is-ancestor", latest, "HEAD"], cwd=folder,
                         capture_output=True).returncode == 0
    return {"kind": "nodes", "name": folder.name, "url": url, "current": here[:7], "latest": latest[:7],
            "behind": bool(latest) and not has, "can_update": True}


def check_plain(name, url, sha):
    latest = remote_head(url)
    return {"kind": "nodes", "name": name, "url": url, "current": sha[:7], "latest": latest[:7],
            "behind": bool(latest) and not latest.startswith(sha), "can_update": False}


def _hf(path):
    with urllib.request.urlopen(urllib.request.Request("https://huggingface.co/" + path,
                                                       headers={"User-Agent": "update-check"}), timeout=20) as r:
        return json.loads(r.read())


def model_local(folder):
    return [f for f in pathlib.Path(folder).iterdir() if f.is_file() and f.suffix not in (".old", ".new")]


def check_model(folder):
    """One LM Studio model folder (<publisher>/<repository>): behind when its Hugging Face repository changed after
    the newest file here was downloaded."""
    folder = pathlib.Path(folder)
    repo = f"{folder.parent.name}/{folder.name}"
    files = model_local(folder)
    if not files:
        return None
    got = max(f.stat().st_mtime for f in files)
    changed = calendar.timegm(time.strptime(_hf(f"api/models/{repo}")["lastModified"][:19], "%Y-%m-%dT%H:%M:%S"))  # UTC
    day = lambda t: time.strftime("%Y-%m-%d", time.localtime(t))
    return {"kind": "model", "name": repo, "url": f"https://huggingface.co/{repo}", "current": day(got),
            "latest": day(changed), "behind": changed > got + 3600, "can_update": True}


def places(comfy_dir=None):
    """Everything worth watching: {name: {"how": "git" | "plain" | "model", "path": folder}}."""
    out = {}
    dirs = [ROOT / "custom_nodes"]
    if comfy_dir:
        comfy_dir = pathlib.Path(comfy_dir)
        if (comfy_dir / ".git").exists():
            out[comfy_dir.name] = {"how": "git", "path": comfy_dir}
        dirs.append(comfy_dir / "custom_nodes")
    for base in dirs:
        for d in sorted(base.glob("*")) if base.is_dir() else []:
            if (d / ".git").exists():
                out[d.name] = {"how": "git", "path": d}
            elif d.name in PLAIN:
                out[d.name] = {"how": "plain", "path": d}
    for d in sorted(LMS_MODELS.glob("*/*")) if LMS_MODELS.is_dir() else []:
        if d.is_dir():
            out[f"{d.parent.name}/{d.name}"] = {"how": "model", "path": d}
    return out


def targets(comfy_dir=None):
    """(what to call it, the check) for everything worth watching."""
    look = {"git": lambda n, p: check_git(p), "plain": lambda n, p: check_plain(n, *PLAIN[n]),
            "model": lambda n, p: check_model(p)}
    return [(n, lambda n=n, pl=pl: look[pl["how"]](n, pl["path"])) for n, pl in places(comfy_dir).items()]


def check(comfy_dir=None):
    """Look at everything now. Returns and saves the state."""
    with _lock:
        items, failed = [], []
        for name, fn in targets(comfy_dir):
            try:
                it = fn()
                if it:
                    items.append(it)
            except Exception as e:                    # no network, a private or renamed repository: say so, go on
                failed.append({"name": name, "why": str(e)[:160]})
        return _save(checked_at=time.time(), items=items, failed=failed)


# ---------------------------------------------------------------- snoozing
def snooze(name, days=7):
    """Stop mentioning this item for some days (0: mention it again)."""
    z = dict(load()["snoozed"])
    z.pop(name, None)
    if days:
        z[name] = {"until": time.time() + days * 86400}
    return _save(snoozed=z)


def _skip_version(name):
    """After going back: stay quiet about the version that was bad, until the source has a newer one."""
    s = load()
    latest = next((i["latest"] for i in s["items"] if i["name"] == name), None)
    return _save(snoozed={**s["snoozed"], name: {"latest": latest}})


def _asleep(item, z, now):
    if not z:
        return False
    return now < z["until"] if "until" in z else z.get("latest") == item["latest"]


def view():
    s, now = load(), time.time()
    behind = [i for i in s["items"] if i.get("behind")]
    awake = [i for i in behind if not _asleep(i, s["snoozed"].get(i["name"]), now)]
    hist, seen = [], set()
    for h in s["history"][:8]:                        # newest first; only an item's newest update can be undone
        hist.append({k: v for k, v in h.items() if not k.endswith("_full")}
                    | {"can_rollback": h["name"] not in seen and h["status"] == "ok"
                       and (h["how"] == "git" or bool(h.get("old_kept")))})
        seen.add(h["name"])
    return {"checked_at": s["checked_at"], "behind": awake, "watched": len(s["items"]), "failed": s.get("failed", []),
            "snoozed": [{"name": i["name"], "until": s["snoozed"][i["name"]].get("until")} for i in behind if i not in awake],
            "history": hist, "job": s["job"]}


# ---------------------------------------------------------------- changing a git checkout
def git_update(folder):
    """Fast-forward to the source's newest commit. Returns (commit before, commit now)."""
    prev = _git("rev-parse", "HEAD", cwd=folder)
    _git("fetch", "-q", "origin", cwd=folder, timeout=600)
    latest = remote_head("origin", cwd=folder)
    _git("merge", "--ff-only", "-q", latest, cwd=folder, timeout=120)
    return prev, _git("rev-parse", "HEAD", cwd=folder)


def git_back(folder, sha):
    """Back to an earlier commit; files changed by hand here are kept (and stop it when they are in the way)."""
    _git("reset", "--keep", "-q", sha, cwd=folder, timeout=120)


def pip_sync(folder, a, b):
    """Install the checkout's requirements when they differ between commits a and b."""
    req = pathlib.Path(folder) / "requirements.txt"
    same = subprocess.run(["git", "diff", "--quiet", a, b, "--", "requirements.txt"], cwd=folder).returncode == 0
    if same or not req.is_file():
        return False
    p = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(req)],
                       capture_output=True, text=True, timeout=1800, encoding="utf8", errors="replace")
    if p.returncode:
        raise RuntimeError("Installing the requirements failed: " + (p.stderr or p.stdout).strip()[-300:])
    return True


# ---------------------------------------------------------------- changing a model
def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def model_source(repo):
    """{file name: (size, sha256)} of the big files in the model's repository now."""
    return {f["path"]: (f["size"], f["lfs"]["oid"]) for f in _hf(f"api/models/{repo}/tree/main") if f.get("lfs")}


def download(url, dst, say=lambda s: None):
    req = urllib.request.Request(url, headers={"User-Agent": "update-check"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dst, "wb") as f:
        total, got, told = int(r.headers.get("Content-Length") or 0), 0, 0
        for block in iter(lambda: r.read(1 << 22), b""):
            f.write(block)
            got += len(block)
            if time.time() - told > 2:
                told = time.time()
                say(f"downloading {pathlib.Path(dst).name[:-4]}: {got / 2**30:.1f} of {total / 2**30:.1f} GB")


def model_update(folder, say=lambda s: None):
    """Fetch every file here that differs from the source, check it against the source's checksum, and only then put
    it in place. The files replaced are kept beside the new ones as <name>.old, for a rollback. Returns their names."""
    folder = pathlib.Path(folder)
    repo = f"{folder.parent.name}/{folder.name}"
    source = model_source(repo)
    fresh = []
    try:
        for f in model_local(folder):
            want = source.get(f.name)
            say(f"comparing {f.name} with the source")
            if not want or (f.stat().st_size == want[0] and sha256(f) == want[1]):
                continue
            new = f.with_name(f.name + ".new")
            download(f"https://huggingface.co/{repo}/resolve/main/{f.name}", new, say)
            say(f"checking {f.name}")
            if sha256(new) != want[1]:
                raise RuntimeError(f"The download of {f.name} does not match the source's checksum.")
            fresh.append(f)
    except Exception:
        for n in folder.glob("*.new"):
            n.unlink(missing_ok=True)
        raise
    for f in fresh:
        old = f.with_name(f.name + ".old")
        old.unlink(missing_ok=True)
        f.rename(old)
        f.with_name(f.name + ".new").rename(f)
    return [f.name for f in fresh]


def model_back(folder):
    """Put the kept old files back. Returns their names."""
    back = []
    for old in pathlib.Path(folder).glob("*.old"):
        cur = old.with_name(old.name[:-4])
        cur.unlink(missing_ok=True)
        old.rename(cur)
        back.append(cur.name)
    return back


def model_old(folder):
    """Bytes of the old copies kept for a rollback."""
    return sum(o.stat().st_size for o in pathlib.Path(folder).glob("*.old"))


def drop_old(name, comfy_dir=None):
    """Delete a model's kept old copies: its update can no longer be rolled back."""
    pl = places(comfy_dir).get(name)
    if not pl or pl["how"] != "model":
        raise ValueError("No such model")
    for o in pathlib.Path(pl["path"]).glob("*.old"):
        o.unlink()
    with _state_lock:
        _save(history=[{**h, "old_kept": 0} if h["name"] == name else h for h in load()["history"]])


# ---------------------------------------------------------------- update -> test -> keep or go back
class Hooks:
    """What an update needs from the Director. The real one is comfy_runner.UpdateHooks."""
    def busy(self): return ""                       # why this is not the moment (something rendering), or ""
    def pause(self, on): pass                       # hold the queue while files change
    def restart_comfy(self, say): pass              # stop ComfyUI, start it again, wait until it answers
    def test_nodes(self, say): return []            # [{"name", "ok", "detail"}]
    def test_model(self, lms_id, say): return []


def _job(**changes):
    with _state_lock:
        return _save(job={**(load()["job"] or {}), **changes})["job"]


def _record(entry):
    with _state_lock:
        return _save(history=([entry] + load()["history"])[:30])


def run(what, name, comfy_dir, hooks, say=print):
    """what: 'update' or 'rollback'. Runs to the end and returns the job as it finished. One at a time."""
    if not _job_lock.acquire(blocking=False):
        raise RuntimeError("Another update is running.")
    try:
        pl = places(comfy_dir).get(name)
        if not pl or pl["how"] == "plain":
            raise ValueError(f"{name} cannot be updated from here.")
        why = hooks.busy()
        if why:
            raise RuntimeError(why)
        _save(job={"name": name, "what": what, "status": "running", "step": "starting", "tests": [], "error": "",
                   "at": time.time()})
        step = lambda s: _job(step=s)
        hooks.pause(True)
        try:
            job = (_update if what == "update" else _rollback)(name, pl, hooks, step)
            say(f"updates  {what} {name}: {job['status']}  {job['step']}  {job.get('error', '')}")
        except Exception as e:
            job = _job(status="error", error=str(e)[:400], step="stopped")
            say(f"updates  {what} {name} failed: {e}")
        finally:
            hooks.pause(False)
        try:
            check(comfy_dir)
        except Exception:
            pass
        return job
    finally:
        _job_lock.release()


def _tests(pl, name, hooks, step):
    step("testing")
    say = lambda s: step("testing: " + s)
    tests = hooks.test_model(LMS_IDS.get(name), say) if pl["how"] == "model" else hooks.test_nodes(say)
    _job(tests=tests)
    return tests


def _update(name, pl, hooks, step):
    folder = pl["path"]
    if pl["how"] == "git":
        step("fetching the new version")
        prev, new = git_update(folder)
        if prev == new:
            return _job(status="done", step="already up to date")
        undo = lambda: (git_back(folder, prev), pip_sync(folder, new, prev))
        try:
            step("installing its requirements")
            pip_sync(folder, prev, new)
            step("restarting ComfyUI")
            hooks.restart_comfy(lambda s: step("restarting ComfyUI: " + s))
            tests = _tests(pl, name, hooks, step)
        except Exception as e:
            tests = [{"name": "The update itself", "ok": False, "detail": str(e)[:300]}]
        entry = {"name": name, "how": "git", "from": prev[:7], "to": new[:7], "from_full": prev}
    else:
        changed = model_update(folder, step)
        if not changed:
            for f in model_local(folder):               # the same files as the source: only their date was old
                f.touch()
            return _job(status="done", step="already the same as the source")
        undo = lambda: model_back(folder)
        tests = [{"name": "The download matches the source's checksum", "ok": True, "detail": ", ".join(changed)}]
        try:
            tests += _tests(pl, name, hooks, step)
        except Exception as e:
            tests.append({"name": "Testing the model", "ok": False, "detail": str(e)[:300]})
        entry = {"name": name, "how": "model", "from": "the copy before", "to": time.strftime("%Y-%m-%d"),
                 "old_kept": model_old(folder)}
    _job(tests=tests)
    if all(t["ok"] for t in tests):
        _record({**entry, "at": time.time(), "status": "ok", "tests": tests})
        return _job(status="done", step="updated; every test passed")
    step("a test failed: going back to the version before")
    undo()
    if pl["how"] == "git":
        hooks.restart_comfy(lambda s: step("going back: " + s))
    _skip_version(name)
    _record({**entry, "at": time.time(), "status": "went back", "tests": tests, "old_kept": 0})
    return _job(status="error", step="went back to the version before",
                error="A test failed after the update, so the version before is back in place.")


def _rollback(name, pl, hooks, step):
    h = next((x for x in load()["history"] if x["name"] == name), None)
    if not h or h["status"] != "ok":
        raise ValueError(f"There is no update of {name} to roll back.")
    folder = pl["path"]
    step("going back to the version before")
    if pl["how"] == "git":
        now = _git("rev-parse", "HEAD", cwd=folder)
        git_back(folder, h["from_full"])
        pip_sync(folder, now, h["from_full"])
        hooks.restart_comfy(lambda s: step("restarting ComfyUI: " + s))
    elif not model_back(folder):
        raise ValueError("The old copy of this model is no longer kept.")
    tests = _tests(pl, name, hooks, step)
    _skip_version(name)
    with _state_lock:
        hist, done = [], False
        for x in load()["history"]:                   # the newest entry of this item is the one undone
            if x["name"] == name and not done:
                x, done = {**x, "status": "rolled back", "old_kept": 0}, True
            hist.append(x)
        _save(history=hist)
    ok = all(t["ok"] for t in tests)
    return _job(status="done" if ok else "error", step="rolled back" + ("; every test passed" if ok else ""),
                error="" if ok else "Rolled back, but a test still fails. Look at the tests below.")


def start(what, name, comfy_dir, hooks, say=print):
    """Run in the background; the page reads the job from view()."""
    if _job_lock.locked():
        raise RuntimeError("Another update is running.")

    def guard():
        try:
            run(what, name, comfy_dir, hooks, say)
        except Exception as e:                        # refused before it began (busy, unknown name)
            _save(job={"name": name, "what": what, "status": "error", "step": "not started", "tests": [],
                       "error": str(e)[:400], "at": time.time()})
    threading.Thread(target=guard, daemon=True, name="update").start()


def watch(comfy_dir=None, say=print):
    """Run in a thread: a check when the last one is a day old, looked at every half hour."""
    j = load()["job"]
    if j and j.get("status") == "running":            # the Director was restarted in the middle of one
        _save(job={**j, "status": "error", "error": "Interrupted when the Director restarted. Check now, then try again."})

    def loop():
        time.sleep(90)                               # let the Director start first
        while True:
            try:
                if time.time() - load()["checked_at"] > EVERY:
                    s = check(comfy_dir)
                    behind = [i["name"] for i in s["items"] if i.get("behind")]
                    say(f"updates  checked {len(s['items'])}, behind: {', '.join(behind) or 'none'}"
                        + (f", could not check {len(s['failed'])}" if s["failed"] else ""))
            except Exception as e:
                say(f"updates  check failed: {e}")
            time.sleep(1800)
    threading.Thread(target=loop, daemon=True, name="updates").start()
