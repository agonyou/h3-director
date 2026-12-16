"""Iterate: fix rounds until a take or film is clean, within limits the owner sets.

Each round, on the newest version:
  1. collect every finding still open (open, agreed, marked wrong, or still wrong after a fix), leaving out app
     problems (a new prompt can't fix those) and findings already handed to the owner;
  2. a second look at more frames, for findings the language model made: only the ones it confirms are acted on, the
     rest go to the owner. Measured rules and the owner's own calls and notes are trusted as they are;
  3. per clip, the next way of fixing it: (1) rewrite the prompt, same seed; (2) a different camera angle on the hard
     moment and a new seed; (3) simplify the shot and a new seed; after three tries the clip's findings go to the owner, with what was tried;
  4. every clip that needs it is rendered into ONE new version; the monitor re-checks just those findings, and the next
     round starts by itself.
It stops when nothing is left, after the rounds or GPU minutes the owner allowed, when a round fixes nothing, or when the
owner presses Stop. The renders wait in the shared queue like any other, so other people's turns are kept.

The state lives on the run Iterate was pressed on (rec["iterate"]), on disk, so a restart of the runner picks it up again.
"""
import time

MAX_ROUNDS = 3
BUDGET_MIN = 30
MAX_TRIES = 3
ACTIVE = ("open", "agreed", "wrong", "escalated")
WAYS = {1: "rewrite the prompt", 2: "a different camera angle, new seed", 3: "simplify the shot, new seed"}
ANGLE = ("- The earlier fix did not work. Film the hard moment from a different camera angle than now (for example "
         "wider or closer, from the side, from behind a subject, higher or lower), one the clip's style allows, so the "
         "problem is shown another way. Keep the story beat and what the user liked. Say which angle in \"changes\".")
SIMPLIFY = ("- The earlier fixes did not work. Simplify this clip: at most two shots with one main action each (drop or "
            "merge the rest), a calmer camera, the subjects large and clear in frame, and more of the clip's time for "
            "the hard moment. Keep the story beat.")
UNCHANGED = ("- Your last answer changed nothing in the prompt. Change the shot (and keep, if a look drifted) so the "
             "problems above are actually fixed, and say what you changed in \"changes\".")
OUTCOMES = {   # why it stopped -> what the owner sees; worst first (see ITERATING.md)
    "failed": "A version failed to render or was cancelled.",
    "app_problem": "What is left is an app problem; a new prompt can't fix it. Report it.",
    "budget": "Stopped at the GPU time you allowed; findings are left.",
    "rounds": "Stopped after the rounds you allowed; findings are left.",
    "no_progress": "Stopped: the last round fixed nothing.",
    "stopped": "You stopped it.",
    "needs_you": "No more automatic fixes: what is left needs your call.",
    "for_you": "No findings left; some checks need your eyes or ears before you approve.",
    "clean": "Clean: nothing left to fix or check. Ready to approve.",
}


def _log(event, **kw):
    import fidelity
    fidelity.log(event, **kw)


def cr():
    import comfy_runner
    return comfy_runner


def running_on(rid, runs=None):
    """The run whose iteration is working on this version, if any."""
    for r in runs if runs is not None else cr().load_runs(400):
        st = r.get("iterate") or {}
        if st.get("status") == "running" and (st.get("current") == rid or r["id"] == rid):
            return r["id"]
    return None


def start(rid, owner, rounds=MAX_ROUNDS, budget=BUDGET_MIN):
    c = cr()
    rec = c.read_run(rid)
    if rec.get("kind") not in ("film", "director") or rec.get("film"):
        raise ValueError("Iterate works on a Director take or a whole film")
    runs = c.load_runs(400)
    if rec.get("kind") == "film":
        newest = c.newest_version(rid, runs)
        if newest != rid:
            raise ValueError(f"There is a newer version ({c.read_run(newest).get('workflow')}): iterate on that one")
    if running_on(rid, runs):
        raise ValueError("It is already iterating")
    rec["iterate"] = {"status": "running", "round": 0, "max_rounds": max(1, min(int(rounds), 6)),
                      "budget_min": max(5, min(float(budget), 240)), "used_min": 0.0, "current": rid, "owner": owner,
                      "started": time.time(), "tries": {}, "outcome": "", "note": "",
                      "history": [{"version": rid, "label": rec.get("workflow", ""), "round": 0, "open": None}]}
    c.save_run(rec)
    _log("iterate_start", run=rid, rounds=rec["iterate"]["max_rounds"], budget=rec["iterate"]["budget_min"])
    return rec


def stop(rid, why="stopped"):
    c = cr()
    rec = c.read_run(rid)
    st = rec.get("iterate") or {}
    if st.get("status") == "running":
        for j in list(c.JOBS.values()):
            if j["kind"] == "iterate" and j["payload"].get("id") == rid and j["status"] == "waiting":
                j.update(status="cancelled", finished=time.time())
        _finish(rec, why)
    return rec


def _finish(rec, outcome, note=""):
    st = rec["iterate"]
    st.update(status="done", outcome=outcome, note=note or OUTCOMES.get(outcome, ""), finished=time.time())
    cr().save_run(rec)
    _log("iterate_end", run=rec["id"], outcome=outcome, rounds=st["round"], used_min=round(st["used_min"], 1))
    return rec


# ---------------------------------------------------------------- where the findings are
def items_of(cur):
    """{clip (0 for a take): [(record id, list name, item)]} for every check of the version."""
    c = cr()
    out = {}
    if cur.get("kind") == "film":
        cont = (cur.get("fidelity") or {}).get("continuity") or {}
        for k, pid in enumerate(cur["parts"], 1):
            pf = c.read_run(pid).get("fidelity") or {}
            out[k] = [(pid, w, i) for w in ("checks", "owner", "rules") for i in pf.get(w, [])]
            out[k] += [(cur["id"], f"continuity:{k}", i) for i in cont.get(str(k), [])]
    else:
        f = cur.get("fidelity") or {}
        out[0] = [(cur["id"], w, i) for w in ("checks", "owner", "rules") for i in f.get(w, [])]
    return out


def _active(i):
    return i.get("status") in ACTIVE and i.get("fix") != "pipeline" and not i.get("owner_call")


def open_count(cur):
    return sum(_active(i) for lst in items_of(cur).values() for _, _, i in lst)


def _update(rid, where, item_id, **changes):
    import fidelity
    c = cr()
    rec = c.read_run(rid)
    f = rec.get("fidelity") or {}
    lst = f.get("continuity", {}).get(where.split(":")[1], []) if where.startswith("continuity:") else f.get(where, [])
    for i in lst:
        if i.get("id") == item_id:
            i.update(changes)
    if rec.get("kind") == "film":
        f.update(c.film_fidelity(rec))
        rec["fidelity"] = f
    else:
        rec["fidelity"] = {**fidelity.finish(f), "status": f.get("status", "done")}
    c.save_run(rec)


def _ready(cur):
    return cur.get("status") == "done" and (cur.get("fidelity") or {}).get("status") == "done"


def unchanged(before, after):
    """True when a rewrite left every section the fix can change as it was (ignoring spacing)."""
    norm = lambda t: " ".join(str(t or "").split())
    return all(norm(before.get(k)) == norm(after.get(k)) for k in ("summary", "keep", "shot", "sound"))


def made_progress(history, n):
    """Did the last round help? Judged on the clips it redid (history[-1]["clips"]): a chained film remakes the later
    clips too, and their new rolls say nothing about whether the fixes worked; they get their own fixes next round.
    Older records without per-clip counts: the total open, as before."""
    if len(history) < 2 or history[-2].get("open") is None:
        return True
    prev, now = history[-2], history[-1]
    before, after, clips = prev.get("open_by_clip"), now.get("open_by_clip"), now.get("clips")
    if before and after and clips:
        return sum(after.get(str(k), 0) for k in clips) < sum(before.get(str(k), 0) for k in clips)
    return n < prev["open"]


# ---------------------------------------------------------------- the loop
def tick(runs=None):
    """From the runner's loop: an iteration whose newest version is rendered and checked gets its next round queued
    (also after a restart). A version that failed ends it."""
    c = cr()
    for rec in runs if runs is not None else c.load_runs(200):
        st = rec.get("iterate") or {}
        if st.get("status") != "running":
            continue
        try:
            cur = c.read_run(st["current"])
        except Exception:
            _finish(c.read_run(rec["id"]), "failed", "The version it was working on is gone.")
            continue
        if cur.get("status") in ("error", "cancelled"):
            _finish(c.read_run(rec["id"]), "failed", f"{cur.get('workflow')} {cur['status']}: {cur.get('error', '')}".strip())
            continue
        f = cur.get("fidelity") or {}
        if f.get("status") == "error" and "restarted" in (f.get("error") or ""):
            c.queue_monitor(cur)                  # the check was lost in a restart: run it again, keep iterating
            continue
        if f.get("status") == "error":
            _finish(c.read_run(rec["id"]), "failed", f"The check of {cur.get('workflow')} failed: press Check again, then Iterate.")
            continue
        if cur.get("status") == "done" and not f.get("status") and cur["id"] != rec["id"]:
            cur["monitor"] = True                 # a round's version that nobody queued a check for: check it now
            c.save_run(cur)
            c.queue_monitor(cur)
            continue
        if _ready(cur) and not any(j["kind"] == "iterate" and j["payload"].get("id") == rec["id"]
                                   and j["status"] in ("waiting", "running") for j in c.JOBS.values()):
            c.add_lm_job("iterate", {"id": rec["id"]}, st.get("owner", ""), est=1.5)


def step(comfy, root_id):
    """One round (a language-model job): second look, fixes, the new version. Returns what it did."""
    import director, fidelity
    c = cr()
    root = c.read_run(root_id)
    st = root.get("iterate") or {}
    if st.get("status") != "running":
        return {"skipped": "not iterating"}
    cur = c.read_run(st["current"])
    if not _ready(cur):
        return {"skipped": "the version isn't checked yet"}
    found = items_of(cur)
    left = {k: [x for x in lst if _active(x[2])] for k, lst in found.items()}
    left = {k: v for k, v in left.items() if v}
    n = sum(len(v) for v in left.values())
    st["history"][-1]["open"] = n
    st["history"][-1]["open_by_clip"] = {str(k): len(left.get(k, [])) for k in found}
    c.save_run(root)
    chained = cur.get("kind") == "film" and bool(cur.get("chain"))
    all_items = [x[2] for lst in found.values() for x in lst]
    if not n:
        app = any(i.get("fix") == "pipeline" and i.get("status") in ACTIVE for i in all_items)
        owner = any(i.get("owner_call") and i.get("status") in ACTIVE for i in all_items)
        asks = any(i.get("status") == "ask" for i in all_items)
        return _finish(root, "app_problem" if app else "needs_you" if owner else "for_you" if asks else "clean")["iterate"]
    if st["round"] >= st["max_rounds"]:
        return _finish(root, "rounds")["iterate"]
    if not made_progress(st["history"], n):
        return _finish(root, "no_progress")["iterate"]

    targets, ways, reseed = {}, {}, set()
    with director.lm_session(comfy, doing="iterating: a second look and fixes") as ask:
        for k, lst in sorted(left.items()):
            src = c.source_of(cur["id"], k) if k else c.source_of(cur["id"])
            # 2. a second look at what the language model found; the owner's calls and measured rules stand
            doubt = [i for _, _, i in lst if i.get("kind") not in ("rule", "human") and i.get("status") not in ("agreed", "wrong")]
            if doubt:
                verdicts = fidelity.second_look(ask, src, doubt)
                if verdicts:
                    for rid, where, i in lst:
                        v = verdicts.get(i["id"])
                        if v and v[0] != "no":
                            _update(rid, where, i["id"], status="ask", second_look=v[0],
                                    note=f"A second look didn't confirm this ({v[1] or v[0]}): your call.")
                            i["status"] = "ask"
                    lst = [x for x in lst if x[2]["status"] != "ask"]
            if not lst:
                continue
            # 3. the next way of fixing this clip
            pf_round = (c.read_run(src["run"]["id"]).get("fidelity") or {}).get("round")
            tries = st["tries"].get(str(k), 1 if pf_round == 2 else 0) + 1
            if tries > MAX_TRIES and chained and any(t < k for t in targets):
                # in a chained film this clip is made again anyway (it continues from an earlier clip redone this
                # round): give it the simplest fix rather than a blind re-roll of what was already tried
                tries = MAX_TRIES
            if tries > MAX_TRIES:
                for rid, where, i in lst:
                    _update(rid, where, i["id"], owner_call=True, status="escalated",
                            note=f"Tried {MAX_TRIES} ways ({'; '.join(WAYS.values())}); still wrong. Your call.")
                continue
            st["tries"][str(k)] = tries
            liked = fidelity.liked_of([i for _, _, i in found[k]])      # kept in the rewrite, then re-checked
            items = [i for _, _, i in lst] + liked
            notes = fidelity.fix_notes(items, liked)
            if tries == 2:
                notes += "\n" + ANGLE
            if tries >= 3:
                notes += "\n" + SIMPLIFY
            if tries >= 2 or any(i.get("fix") == "render" for i in items):
                reseed.add(k)
            frames = [(i["frame"], str(c.ROOT / i["frame_file"])) for i in items if i.get("frame_file")][:4] or c.result_frames(src)
            res = director.fix_prompt(comfy, "h3", src["sections"], c.abs_refs(src["refs"]), notes, frames,
                                      seconds=src["seconds"], ask=ask, style=src.get("style"))
            if unchanged(src["sections"], res["sections"]):      # the model handed the prompt back as it was: once more
                again = director.fix_prompt(comfy, "h3", src["sections"], c.abs_refs(src["refs"]), notes + "\n" + UNCHANGED,
                                            frames, seconds=src["seconds"], ask=ask, style=src.get("style"))
                if not unchanged(src["sections"], again["sections"]):
                    res = again
                else:
                    reseed.add(k)                 # the same prompt again: a new seed, or the render repeats exactly
                _log("iterate_unchanged", run=root_id, clip=k, retried_ok=res is again)
            targets[k] = (res["sections"], items, res.get("changes", ""), src)
            ways[k] = WAYS[min(tries, 3)] if not (tries == 1 and k in reseed) else "rewrite, new seed (black or silent)"
    root = c.read_run(root_id)
    root["iterate"]["tries"] = st["tries"]
    st = root["iterate"]
    if not targets:
        c.save_run(root)
        return step_after_triage(root_id)
    # the GPU minutes this round needs, against what is left
    est = sum(director.minutes_for(t[3]["size"], t[3]["seconds"], any(r["kind"] == "video" for r in t[3]["refs"]))
              for t in targets.values())
    if st["used_min"] + est > st["budget_min"]:
        return _finish(root, "budget", f"The next round needs about {est:.0f} min; {st['budget_min'] - st['used_min']:.0f} min "
                                       "of the time you allowed is left.")["iterate"]
    keep = lambda items: [{x: i.get(x) for x in ("id", "kind", "want", "seen", "note", "subject", "frame", "verdict",
                                                 "status", "fix", "said", "by", "liked")} for i in items]
    owner = st.get("owner") or root.get("owner", "")
    if cur.get("kind") == "film":
        new = c.redo_film_clips(comfy, cur["id"], {k: t[0] for k, t in targets.items()}, c._CACHE, owner,
                                new_seed=reseed, recheck={k: keep(t[1]) for k, t in targets.items()}, iteration=root_id)
    else:
        sections, items, _, _ = targets[0]
        d = {**cur["director"], "takes": 1, "sections": {**cur["director"].get("sections", {}), **sections},
             "seed": "random" if 0 in reseed else cur["values"].get("seed"),
             "name": (cur["director"].get("name") or "clip"), "monitor": True}
        new = c.start_director_run(comfy, d, c._CACHE, owner)[0]
        new.update(recheck=keep(items), fixes=cur["id"], iteration=root_id)
        c.save_run(new)
    st["round"] += 1
    st["used_min"] = round(st["used_min"] + est, 1)
    st["current"] = new["id"]
    st["history"].append({"version": new["id"], "label": new.get("workflow", ""), "round": st["round"], "open": None,
                          "clips": sorted(targets), "ways": {str(k): w for k, w in ways.items()},
                          "changes": {str(k): t[2] for k, t in targets.items()}})
    c.save_run(root)
    _log("iterate_round", run=root_id, round=st["round"], version=new["id"], clips=sorted(targets),
                   findings=sum(1 for t in targets.values() for i in t[1] if not i.get("liked")),
                   ways={str(k): w for k, w in ways.items()})
    return {"round": st["round"], "version": new["id"], "clips": sorted(targets)}


def step_after_triage(root_id):
    """Nothing left to render after the second look and the try limit: work out how it ended."""
    c = cr()
    root = c.read_run(root_id)
    cur = c.read_run(root["iterate"]["current"])
    items = [x[2] for lst in items_of(cur).values() for x in lst]
    root["iterate"]["history"][-1]["open"] = sum(_active(i) for i in items)
    owner = any(i.get("owner_call") for i in items)
    app = any(i.get("fix") == "pipeline" and i.get("status") in ACTIVE for i in items)
    return _finish(root, "app_problem" if app and not owner else "needs_you" if owner else "for_you")["iterate"]
