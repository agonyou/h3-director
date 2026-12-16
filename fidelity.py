"""Fidelity monitor: checks a finished take or film against its prompt, the way the foreman's review gate checks a
pull request against its blueprint (govee-sports-agent/FOREMAN.md).

  * It comes to the clip cold: it sees only the prompt (the contract), the reference pictures and frames of the
    result, never the story idea or why the prompt says what it says.
  * The checklist comes from the prompt itself, not from the model: for every shot, "does this happen", "does each
    subject still look like its reference", "is it free of AI artefacts"; between film clips, "does it continue".
  * Blocking bar: a finding blocks only if the model says "no" AND says what the frames show instead (no frame, no
    finding). Everything it can't tell from frames (sound, dialogue, voices, anything "unclear") becomes a check for
    the owner's eyes or ears, like needs-verification issues.
  * One fix round: the findings the owner agrees with are written into a fixed prompt, only those clips are rendered
    again, and the re-check looks only at those findings. Whatever still fails after that goes to the owner; there is
    never a third automatic round.
  * A film is approved only when nothing is left open (or the owner approves it anyway, which is logged).
  * Every review, owner decision and re-check is logged in runs/fidelity_log.jsonl, to see how often the monitor is
    right and tune the bar.
"""
import hashlib
import json
import pathlib
import re
import time

import director

ROOT = pathlib.Path(__file__).resolve().parent
RUNS = ROOT / "runs"
LOG = RUNS / "fidelity_log.jsonl"

CHECK_SYSTEM = """You are the fidelity monitor of an AI video pipeline. You check ONE shot of a generated clip against
what its prompt asked for. You did not write the prompt and know nothing of the story beyond it. You get the checks to
make, reference pictures of the subjects, and frames from the shot, each labelled with its time.
Answer ONLY JSON: {"checks": [{"id": "<check id>", "verdict": "yes" | "no" | "unclear", "seen": "what the frames show, concretely", "frame": "<label of the frame you base it on>"}]}
Give one entry for every check id, in order. Every check is a statement:
- "yes": the frames show it is true.
- "no": the frames clearly show it is false. Then "seen" MUST say exactly what is there instead, and "frame" which frame shows it.
- "unclear": the frames can't tell (it may happen between frames, it is too small, or it is about sound).
Judge only what is visible: frames have no sound. Small differences in style, camera distance, lighting or angle are "yes".
Checks that start "Style" or "Genre" ask about the look of the shot itself (framing, light, colour, camera height):
judge those plainly from the frames; "no" when the frames clearly look otherwise.
For a look check, compare the subject in the frames with its reference pictures; if the subject is not in any frame,
answer "unclear" (the action check covers whether it should be there).
Say "no" only for what a viewer would notice: a missing or different action, a different-looking subject (other
species, breed, colours, markings, clothing, or a clearly wrong size next to others), or visible AI artefacts (melting
or merging bodies, extra or missing limbs, smeared faces, garbled text, things popping in or out)."""

RECHECK_SYSTEM = """You are the fidelity monitor of an AI video pipeline doing a RE-CHECK. An earlier version of this clip
failed some checks; the prompt was fixed and the clip rendered again. Check ONLY the statements you are given against
the frames of the new version, each frame labelled with its time.
Answer ONLY JSON: {"checks": [{"id": "<check id>", "verdict": "yes" | "no" | "unclear", "seen": "what the frames show, concretely", "frame": "<frame label>"}]}
"yes": now true. "no": still false; "seen" must say what is there instead. "unclear": the frames can't tell.
Judge only what is visible; small differences in style, distance or lighting are "yes"."""

CONTINUITY_SYSTEM = """You are the fidelity monitor of an AI video pipeline. A film is made of clips rendered separately and
joined. You get the LAST frame of one clip and the FIRST frame of the next, reference pictures of the characters, and
statements to check. Cuts to a new place or angle are allowed when the statements say so.
Answer ONLY JSON: {"checks": [{"id": "<check id>", "verdict": "yes" | "no" | "unclear", "seen": "what the frames show", "frame": "end of previous" | "start of this clip"}]}
"no" only for a break a viewer would notice (a character's look changes, a character appears or vanishes without a
cut, day turns to night); then "seen" must say what changed."""


# ---------------------------------------------------------------- the checklist (from the prompt, not the model)
def shots_of(shot_text, seconds):
    """[(n, start, end, text)] from '[Shot N] At 00:04.000, ...' lines (one shot for the whole clip if untimed)."""
    found = []
    for m in re.finditer(r"\[Shot (\d+)\]\s*(?:At\s+(\d+):(\d+)(?:\.(\d+))?\s*,?)?\s*(.*?)(?=\[Shot \d+\]|\Z)", shot_text or "", re.S):
        t = int(m.group(2)) * 60 + int(m.group(3)) + (int(m.group(4) or 0) / 10 ** len(m.group(4) or "0")) if m.group(2) else None
        found.append([int(m.group(1)), t, m.group(5).strip()])
    if not found:
        return [(1, 0.0, float(seconds), (shot_text or "").strip())]
    out = []
    for i, (n, t, text) in enumerate(found):
        start = t if t is not None else (seconds * i / len(found))
        nxt = found[i + 1][1] if i + 1 < len(found) and found[i + 1][1] is not None else None
        end = nxt if nxt is not None else (seconds * (i + 1) / len(found) if t is None else float(seconds))
        out.append((n, float(start), max(float(start) + 0.5, float(end)), text))
    return out


def subjects_of(sections, refs):
    """{K: {name, desc, pictures:[paths], kept: bool}} from the subjects and keep sections."""
    tagged = {r["tag"]: r for r in director.tag_refs(refs)}
    names = director.subject_names(sections.get("subjects", ""))
    out = {}
    for line in (sections.get("subjects") or "").splitlines():
        m = re.match(r"\s*<Subject (\d+)>\s+is\s+(.*)", line)
        if not m:
            continue
        k = m.group(1)
        rs = [tagged[t] for t in re.findall(r"<Picture \d+>", line) if t in tagged]
        pics = [r["path"] for r in rs]
        # what the labels and the notes on its pictures say it is and looks like (only its look: no pose or floor)
        kind = director.character_kind(rs, names.get(k, "")) if rs else ""
        seen = next((director.appearance_only(r.get("looks") or "") for r in rs
                     if director.appearance_only(r.get("looks") or "") and not director.several_seen(r.get("looks"))), "")
        out[k] = {"name": names.get(k, f"subject {k}"), "desc": m.group(2), "pictures": pics, "kind": kind, "seen": seen,
                  "setting": bool(re.match(r"the setting", m.group(2), re.I)), "kept": False, "in_shots": None}
    for line in (sections.get("keep") or "").splitlines():
        m = re.match(r"\s*<Subject (\d+)>(.*)", line)
        if m and m.group(1) in out:
            out[m.group(1)]["kept"] = "fully_preserved" in line
            shots = re.findall(r"\[Shot (\d+)\]", m.group(2).split(":")[0])
            if shots:
                out[m.group(1)]["in_shots"] = {int(s) for s in shots}
    return out


def checklist(sections, refs, seconds, music=True, style=None):
    """The checks for one clip, and the owner's checks (what frames can't show). music: ask about the music (once per
    film, not per clip). style: the run's style and genre cards; their look checks go with the clip's longest shot."""
    plain = lambda t: director.plain_text(t, sections, refs)
    subs = subjects_of(sections, refs)
    shots = []
    for n, t0, t1, text in shots_of(sections.get("shot", ""), seconds):
        if not text:
            continue
        checks = [{"id": f"s{n}.action", "kind": "action", "shot": n, "want": plain(text)}]
        for k, s in subs.items():
            if s["kept"] and not s["setting"] and s["pictures"] and f"<Subject {k}>" in text:
                who = f"{s['name']}, {director.an(s['kind'])}," if s["kind"] else s["name"]
                seen = f"; its pictures show: {s['seen'][:180]}" if s["seen"] else ""
                checks.append({"id": f"s{n}.look{k}", "kind": "look", "shot": n, "subject": k,
                               "want": f"{who} looks like its reference pictures ({plain(s['desc'])[:220]}){seen}"})
        checks.append({"id": f"s{n}.clean", "kind": "artefacts", "shot": n,
                       "want": "The frames are free of visible AI artefacts (melting or merging bodies, extra limbs, smeared faces, garbled text)"})
        shots.append({"shot": n, "start": t0, "end": t1, "text": text, "checks": checks})
    if shots and style:
        import styles
        # each look check goes with the longest shot that asks for it (a wide-shot check with a wide shot); a check
        # no shot of this clip asks for is left out here: a close-up clip isn't marked down for not being wide
        by_len = sorted(shots, key=lambda s: s["end"] - s["start"], reverse=True)
        for c in styles.look_checks(style):
            need = styles.check_needs(c)
            main = next((s for s in by_len if not need or re.search(need, s["text"], re.I)), None)
            if main:
                main["checks"].append({**c, "id": f"s{main['shot']}.{c['id']}", "shot": main["shot"]})
    for s in shots:
        s.pop("text", None)
    owner = []
    sound = sections.get("sound") or ""
    for m in re.finditer(r"(<Subject (\d+)>)?[^<]{0,60}?<d>\s*(?:\[[^\]]*\])?\s*(.*?)</d>", sound, re.S):
        who = subs.get(m.group(2) or "", {}).get("name", "someone")
        owner.append({"id": f"o.say{len(owner) + 1}", "kind": "ears", "want": f'{who} says "{m.group(3).strip()}" clearly, in a fitting voice'})
    if re.sub(r"<d>.*?</d>", "", sound, flags=re.S).strip():
        owner.append({"id": "o.sound", "kind": "ears",
                      "want": "Sounds: " + plain(re.sub(r"<d>.*?</d>", "…", sound, flags=re.S))[:300]})
    tune = (sections.get("music") or "").strip()
    if music and tune and not tune.lower().startswith("none"):
        music = tune
        owner.append({"id": "o.music", "kind": "ears", "want": "Music: " + music[:200]})
    return shots, owner, subs


def prompt_hash(sections):
    return hashlib.sha1(json.dumps({k: sections.get(k, "") for k in sorted(sections)}, sort_keys=True).encode()).hexdigest()[:12]


# ---------------------------------------------------------------- looking at the result
def _frames(src, times, tag):
    import comfy_runner as cr
    d = RUNS / src["run"]["id"] / "frames"
    d.mkdir(exist_ok=True)
    out = []
    for t in times:
        t = max(0.05, min(t, float(src["seconds"]) - 0.1))
        f = cr.grab_frame(src["video"], d / f"{tag}_{t:.1f}s.png", t)
        if f:
            out.append((f"{t:.1f} s", f))
    return out


def _content(text, refs_imgs, frames):
    content = [{"type": "text", "text": text}]
    for label, p in refs_imgs:
        part = director._image_part(p)
        if part:
            content += [{"type": "text", "text": f"Reference picture of {label}:"}, part]
    for label, p in frames:
        part = director._image_part(p)
        if part:
            content += [{"type": "text", "text": f"Frame at {label}:"}, part]
    return content


def _ask(ask, system, content, max_tokens):
    """Ask; retry once if the answer is unreadable; after that every check of this call is 'unclear' (for the owner)
    rather than failing the whole review."""
    for attempt in range(2):
        try:
            return ask(system, content, max_tokens, 0.1 if attempt == 0 else 0.3)
        except RuntimeError:
            continue
    return {"checks": [], "_unreadable": True}


NOT_THERE = re.compile(r"\b(not|isn't|is not|aren't|are not)\s+(visible|shown|present|in (any|the|these) (of the )?frames?|seen in)", re.I)


def _answers(data, checks, frames):
    got = {}
    for a in (data.get("checks") if isinstance(data, dict) else None) or []:
        if isinstance(a, dict) and a.get("id"):
            got[str(a["id"]).strip()] = a
    out = []
    for c in checks:
        a = got.get(c["id"], {})
        v = str(a.get("verdict", "unclear")).lower().strip()
        v = v if v in ("yes", "no", "unclear") else "unclear"
        seen = str(a.get("seen", "")).strip()
        if v == "no" and len(seen) < 8:
            v = "unclear"                            # no frame, no finding
        if v == "no" and c["kind"] == "look" and NOT_THERE.search(seen):
            v = "unclear"                            # not in these frames: the action check covers that
        if data.get("_unreadable"):
            seen = "The monitor's answer for this part was unreadable; check it yourself."
        label = str(a.get("frame", "")).strip()
        nums = re.findall(r"\d+(?:\.\d+)?", label)
        pick = None
        if nums and frames:
            t = float(nums[0])
            pick = min(frames, key=lambda f: abs(float(f[0].split()[0]) - t))
        pick = pick or (frames[len(frames) // 2] if frames else None)
        out.append({**c, "verdict": v, "seen": seen,
                    "frame": pick[0] if pick else "", "frame_file": str(pick[1].relative_to(ROOT)).replace("\\", "/") if pick else "",
                    # a style that didn't come through is the owner's call, never a finding on its own
                    "status": ("ask" if c["kind"] == "style" else "open") if v == "no"
                    else ("ask" if v == "unclear" and c["kind"] not in ("artefacts", "style") else "")})
    return out


def review_clip(ask, src):
    """Every check of one clip. Returns the clip's fidelity record."""
    shots, owner, subs = checklist(src["sections"], src["refs"], src["seconds"], music=src.get("clip") in (None, 1),
                                   style=src.get("style"))
    results = []
    for s in shots:
        span = s["end"] - s["start"]
        frames = _frames(src, [s["start"] + span * f for f in (0.2, 0.5, 0.85)], f"s{s['shot']}")
        ref_imgs = []
        for c in s["checks"]:
            if c["kind"] == "look":
                ref_imgs += [(subs[c["subject"]]["name"], p) for p in subs[c["subject"]]["pictures"][:2]]
        text = (f"Shot {s['shot']} of this clip, from {s['start']:.1f} s to {s['end']:.1f} s.\nChecks:\n"
                + "\n".join(f"- {c['id']}: {c['want']}" for c in s["checks"]))
        data = _ask(ask, CHECK_SYSTEM, _content(text, ref_imgs, frames), 2000)
        results += _answers(data, s["checks"], frames)
    for o in owner:
        o.update(verdict="unclear", status="ask", seen="", frame="", frame_file="")
    return finish({"round": 1, "at": time.time(), "model": ask.model, "prompt": prompt_hash(src["sections"]),
                   "checks": results, "owner": owner})


def recheck_clip(ask, src, earlier):
    """Only the findings of the earlier version, against the new one (re-check, not re-review)."""
    todo = [{"id": f"r{i + 1}", "kind": f["kind"], "want": f["want"], "was": f.get("seen", ""), "subject": f.get("subject"),
             **({"said": said_of(f), "by": f.get("by", ""), "liked": bool(f.get("liked"))} if f.get("kind") == "human" else {})}
            for i, f in enumerate(f for f in earlier if f.get("kind") != "rule")]
    secs = float(src["seconds"])
    if not todo:                                 # only rule findings: the rules re-measure those themselves
        return finish({"round": 2, "at": time.time(), "model": ask.model, "prompt": prompt_hash(src["sections"]),
                       "checks": [], "owner": _owner_checks(src)})
    frames = _frames(src, [secs * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)], "re")
    subs = subjects_of(src["sections"], src["refs"])
    ref_imgs = []
    for c in todo:
        if c["kind"] == "look" and c.get("subject") in subs:
            ref_imgs += [(subs[c["subject"]]["name"], p) for p in subs[c["subject"]]["pictures"][:2]]
    text = "Statements to check:\n" + "\n".join(f"- {c['id']}: {c['want']}" for c in todo)
    data = _ask(ask, RECHECK_SYSTEM, _content(text, ref_imgs[:6], frames), 1600)
    res = _answers(data, todo, frames)
    for r in res:
        if r.get("liked"):                       # something the owner liked: kept, or theirs to look at
            r["status"] = "ok" if r["verdict"] == "yes" else "ask"
            if r["status"] == "ask":
                r["note"] = "The fix may have lost this, which you liked: look at it."
            continue
        r["status"] = "fixed" if r["verdict"] == "yes" else "escalated" if r["verdict"] == "no" else "ask"
    return finish({"round": 2, "at": time.time(), "model": ask.model, "prompt": prompt_hash(src["sections"]),
                   "checks": res, "owner": _owner_checks(src)})


SECOND_LOOK_SYSTEM = """You are the second reviewer in an AI video pipeline. The first reviewer reported problems with a
generated clip. Before the clip is rendered again, check whether each problem is REALLY there, using more frames than the
first reviewer saw, each labelled with its time. You get statements of what the clip SHOULD show.
Answer ONLY JSON: {"checks": [{"id": "<id>", "verdict": "yes" | "no" | "unclear", "seen": "what the frames show", "frame": "<frame label>"}]}
"yes": the clip does show it (the reported problem is not real). "no": it clearly does not; "seen" must say what is
there instead. "unclear": the frames can't tell. Small differences in style, distance or lighting are "yes"."""


def second_look(ask, src, items):
    """Look again, at more frames, at findings before acting on them. Returns {item id: (verdict, seen)}."""
    secs = float(src["seconds"])
    frames = _frames(src, [secs * f for f in (0.08, 0.24, 0.4, 0.56, 0.72, 0.9)], "second")
    subs = subjects_of(src["sections"], src["refs"])
    ref_imgs = []
    for c in items:
        if c.get("kind") == "look" and c.get("subject") in subs:
            ref_imgs += [(subs[c["subject"]]["name"], p) for p in subs[c["subject"]]["pictures"][:2]]
    todo = [{"id": f"q{i + 1}", "kind": c.get("kind"), "want": c["want"]} for i, c in enumerate(items)]
    text = "Statements to check:\n" + "\n".join(f"- {t['id']}: {t['want']}" for t in todo)
    data = _ask(ask, SECOND_LOOK_SYSTEM, _content(text, ref_imgs[:6], frames), 1600)
    if data.get("_unreadable"):
        return None                              # no second opinion: the first one stands
    res = _answers(data, todo, frames)
    return {c["id"]: (r["verdict"], r["seen"]) for c, r in zip(items, res)}


def human_item(text, who, existing, liked=False):
    """A person's note on a clip. A problem is a finding they already agree with: the fix rounds act on it without a
    second look, and the re-check of the fixed version asks whether it is gone. Something they liked blocks nothing:
    every rewrite of the clip is told to keep it, and the re-check asks whether the fix kept it."""
    text = " ".join(str(text).split())[:500]
    n = 1 + max([int(m.group(1)) for c in existing if (m := re.fullmatch(r"h(\d+)", str(c.get("id", ""))))] or [0])
    base = {"id": f"h{n}", "kind": "human", "said": text, "by": who, "at": time.time(), "seen": "", "frame": "", "frame_file": ""}
    if liked:
        return {**base, "liked": True, "want": f"The clip still has this, which a viewer liked: {text}",
                "verdict": "yes", "status": "ok"}
    return {**base, "want": f"The clip does not have this problem a viewer reported: {text}", "verdict": "no", "status": "agreed"}


def liked_of(items):
    """The notes of what people liked, still standing."""
    return [c for c in items if c.get("liked") and c.get("status") != "dismissed"]


def fix_notes(items, liked=()):
    """The notes a fix prompt is written from: the problems, then what to keep."""
    out = "\n".join(fix_note(i) for i in items if not i.get("liked"))
    if liked:
        out += "\n\nWhat the user liked in this clip (keep it as it is):\n" + "\n".join(f"- {said_of(c)}" for c in liked)
    return out


def said_of(i):
    return i.get("said") or str(i.get("want", "")).split(": ", 1)[-1]


def fix_note(i):
    """One line of the notes a fix prompt is written from."""
    if i.get("kind") == "human":
        s = f"- A viewer watched this clip and reports a problem: {said_of(i)}. Change the prompt so it does not happen."
        if i.get("status") == "escalated" and i.get("seen"):
            s += f" After the last fix the frames show: {i['seen']}."
        return s
    return (f"- {('At ' + i['frame'] + ': ') if i.get('frame') else ''}it should be: {i['want']}. "
            f"What the result shows instead: {i.get('note') or i.get('seen') or '(see the frame)'}")


def carry_human(old, new):
    """A new review of a clip keeps the notes people added that are not settled yet."""
    ids = {c.get("id") for c in new}
    return new + [c for c in old if c.get("kind") == "human" and c.get("status") not in ("fixed", "dismissed")
                  and c.get("id") not in ids]   # (liked notes are "ok", so they always carry)


def _owner_checks(src):
    _, owner, _ = checklist(src["sections"], src["refs"], src["seconds"], music=src.get("clip") in (None, 1))
    for o in owner:
        o.update(verdict="unclear", status="ask", seen="", frame="", frame_file="")
    return owner


def continuity(ask, prev_src, src, k):
    import comfy_runner as cr
    d = RUNS / src["run"]["id"] / "frames"
    d.mkdir(exist_ok=True)
    a = cr.grab_frame(prev_src["video"], d / f"prev_end.png", from_end=True)
    b = cr.grab_frame(src["video"], d / "start_0.1s.png", 0.1)
    if not (a and b):
        return []
    subs = subjects_of(src["sections"], src["refs"])
    first = shots_of(src["sections"].get("shot", ""), src["seconds"])[0][3]
    first = director.plain_text(first, src["sections"], src["refs"])
    checks = [{"id": f"c{k}.look", "kind": "continuity", "want": "Characters who are in both frames look like the same individuals (same species, colours, clothing)"},
              {"id": f"c{k}.flow", "kind": "continuity", "want": f"The second frame works as the start of this clip after the first: {first[:260]}"}]
    ref_imgs = [(s["name"], s["pictures"][0]) for s in subs.values() if s["kept"] and s["pictures"] and not s["setting"]][:4]
    frames = [("end of previous", a), ("start of this clip", b)]
    data = _ask(ask, CONTINUITY_SYSTEM, _content("Checks:\n" + "\n".join(f"- {c['id']}: {c['want']}" for c in checks), ref_imgs, frames),
               1000)
    res = []
    for r in _answers(data, checks, []):
        pick = frames[0] if "previous" in str(r.get("frame", "")) else frames[1]
        r.update(frame=pick[0], frame_file=str(pick[1].relative_to(ROOT)).replace("\\", "/"))
        res.append(r)
    return res


def finish(fid):
    """Work out the verdict from the checks: flawed (open findings) / unsure (things for the owner) / pass."""
    checks = fid.get("checks", []) + fid.get("continuity", []) + fid.get("rules", [])
    blocking = [c for c in checks if c.get("status") in ("open", "agreed", "escalated", "wrong")]
    asks = [c for c in checks + fid.get("owner", []) if c.get("status") == "ask"]
    fid["verdict"] = "flawed" if blocking else "unsure" if asks else "pass"
    fid["counts"] = {"findings": len([c for c in checks if c.get("verdict") == "no"]), "blocking": len(blocking),
                     "ask": len(asks), "fixed": len([c for c in checks if c.get("status") == "fixed"]),
                     "escalated": len([c for c in checks if c.get("status") == "escalated"])}
    return fid


def log(event, **kw):
    RUNS.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf8") as f:
        f.write(json.dumps({"at": time.time(), "event": event, **kw}, ensure_ascii=False) + "\n")


def log_summary():
    """How often the monitor is right: of the findings the owner judged, how many they agreed with."""
    s = {"reviews": 0, "findings": 0, "agreed": 0, "dismissed": 0, "fixed": 0, "escalated": 0, "approved": 0, "forced": 0,
         "owner_wrong": 0}
    if LOG.exists():
        for line in LOG.read_text(encoding="utf8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            ev = e.get("event")
            if ev == "review":
                s["reviews"] += 1
                s["findings"] += e.get("findings", 0)
            elif ev == "mark":
                key = {"agreed": "agreed", "dismissed": "dismissed", "wrong": "owner_wrong"}.get(e.get("status"))
                if key:
                    s[key] += 1
            elif ev == "recheck":
                s["fixed"] += e.get("fixed", 0)
                s["escalated"] += e.get("escalated", 0)
            elif ev == "approve":
                s["approved"] += 1
                s["forced"] += 1 if e.get("forced") else 0
    judged = s["agreed"] + s["dismissed"]
    s["precision"] = round(s["agreed"] / judged, 2) if judged else None
    return s
