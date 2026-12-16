"""Review rules for the video output: measured on the file itself with ffmpeg, no language model.

The fidelity monitor's language model judges what the frames show, and a small vision model is noisy. These rules are
the hard floor under it, like the foreman's board_check next to its reviewer: the same video always gives the same
answer, they run in seconds, and they never need the GPU.

Every rule result is a check like the monitor's ({id, kind: "rule", want, seen, verdict, status, frame, frame_file})
so the page, the owner's Agree/Dismiss and the approval gate treat them the same way. Each says how it gets fixed:
  * "pipeline": the app made it wrong (size, frame rate, length, a join that lost the sound). A new prompt can't fix
    it, so the fix round leaves it alone; it is a bug to report.
  * "render": the prompt was fine, the render went wrong (black or silent). The fix round renders it again with a
    new seed.
  * "prompt": the picture didn't do what the prompt said (it froze, a timed shot change never came). The fix round
    writes it into the fixed prompt.
"""
import pathlib
import re
import subprocess

import director

ROOT = pathlib.Path(__file__).resolve().parent

# The bar, in one place. Tune here; the tests (tests/test_video_rules.py) pin what each one means.
LENGTH_TOLERANCE = 0.25        # s: a clip may be this much longer or shorter than the length asked for
FILM_TOLERANCE = 0.5           # s: the joined film against its clips added up
BLACK_MIN = 0.5                # s of (near) black picture that counts as a black stretch
BLACK_PIXEL = 0.10             # how dark a pixel must be to count as black (0..1)
FREEZE_MIN = 1.5               # s of picture that doesn't move
FREEZE_NOISE = 0.002           # how little may change to still count as frozen
CUT_SCORE = 0.3                # scene-change score that counts as a cut
CUT_WINDOW = 0.75              # s: a cut this close to a shot's stated start counts as that shot change
SILENT_DB = -50.0              # mean loudness below this is silence
SIZES = {"preview": (640, 352), "full": (864, 480)}
STILL_WORDS = re.compile(r"\b(still|static|motionless|frozen|freeze[sd]?|holds?|pauses?|stops?|tableau)\b", re.I)
DARK_WORDS = re.compile(r"\b(black|blackout|fade[sd]?|darkness|pitch[- ]dark|cut to black)\b", re.I)


def ffmpeg():
    import comfy_runner
    return comfy_runner.ffmpeg_exe()


def probe(path):
    """{ok, duration, width, height, fps, audio, error} from ffmpeg's own description of the file."""
    out = {"ok": False, "duration": None, "width": None, "height": None, "fps": None, "audio": False, "error": ""}
    if not path or not pathlib.Path(path).is_file():
        out["error"] = "no video file"
        return out
    p = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True, timeout=60,
                       encoding="utf8", errors="replace")
    err = p.stderr
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        out["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    v = re.search(r"Stream #\S+.*?Video:.*?(\d{2,5})x(\d{2,5})", err)
    if v:
        out["width"], out["height"] = int(v.group(1)), int(v.group(2))
        f = re.search(r"Video:.*?(\d+(?:\.\d+)?)\s*fps", err)
        out["fps"] = float(f.group(1)) if f else None
    out["audio"] = bool(re.search(r"Stream #\S+.*?Audio:", err))
    out["ok"] = bool(v and out["duration"])
    if not out["ok"]:
        out["error"] = (err.strip().splitlines() or ["ffmpeg could not read it"])[-1][:200]
    return out


def scan(path, audio=True):
    """One decoding pass: black stretches, frozen stretches, cuts, and mean loudness."""
    vf = (f"blackdetect=d={BLACK_MIN}:pix_th={BLACK_PIXEL},freezedetect=n={FREEZE_NOISE}:d={FREEZE_MIN},"
          f"select='gt(scene,{CUT_SCORE})',metadata=print:key=lavfi.scene_score")
    cmd = [ffmpeg(), "-hide_banner", "-nostats", "-i", str(path), "-vf", vf]
    cmd += ["-af", "volumedetect"] if audio else ["-an"]
    p = subprocess.run(cmd + ["-f", "null", "-"], capture_output=True, text=True, timeout=600, encoding="utf8",
                       errors="replace")
    err = p.stderr
    black = [(float(a), float(b)) for a, b in re.findall(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)", err)]
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"freeze_end:\s*([\d.]+)", err)]
    frozen = [(s, ends[i] if i < len(ends) else None) for i, s in enumerate(starts)]
    cuts = [float(t) for t in re.findall(r"pts_time:\s*([\d.]+)\s*\n[^\n]*lavfi\.scene_score", err)]
    m = re.search(r"mean_volume:\s*(-?[\d.]+|-inf)\s*dB", err)
    mean_db = (float("-inf") if m.group(1) == "-inf" else float(m.group(1))) if m else None
    return {"black": black, "frozen": frozen, "cuts": cuts, "mean_db": mean_db}


MIRROR_SCALE = 40.0            # mean luma difference from the mirror image that counts as no symmetry at all
WARM_HUE = (90, 200)           # ffmpeg signalstats' hue angle for red, orange, yellow (teal, blue, green lie outside)


def _stats(cmd):
    """Every lavfi.signalstats.<KEY> that ffmpeg's metadata=print logs, one value per sampled frame."""
    p = subprocess.run(cmd + ["-f", "null", "-"], capture_output=True, text=True, timeout=600, encoding="utf8", errors="replace")
    vals = {}
    for k, v in re.findall(r"lavfi\.signalstats\.(\w+)=(-?[\d.]+)", p.stderr):
        vals.setdefault(k, []).append(float(v))
    return vals


def look_stats(path):
    """What a style is made of, measured on small frames 4 times a second:
    bright (mean luma 0-255), sat (mean colour saturation: ~10 muted film footage, 20 pastel, 40+ strong colour),
    contrast (spread between the dark and light ends of each frame, 0-255), motion (mean change from one sampled frame
    to the next), symmetry (0..1: 1 a perfect mirror image, ~0.5 a centred frame a little off, ~0.1 ordinary footage),
    warm (share of coloured frames whose main hue is red, orange or yellow, 0..1)."""
    base = [ffmpeg(), "-hide_banner", "-nostats", "-i", str(path)]
    a = _stats(base + ["-vf", "fps=4,scale=160:90,signalstats,metadata=print", "-an"])
    m = _stats(base + ["-filter_complex", "[0:v]fps=4,scale=160:90,format=gray,split[a][b];[b]hflip[f];"
                                          "[a][f]blend=all_mode=difference,signalstats,metadata=print", "-an"])
    if not a.get("YAVG"):
        return None
    mean = lambda k, src=a: sum(src.get(k) or [0]) / max(1, len(src.get(k) or []))
    coloured = [h for h, s in zip(a.get("HUEMED", []), a.get("SATAVG", [])) if s >= 8]
    return {"bright": round(mean("YAVG"), 1), "sat": round(mean("SATAVG"), 1),
            "contrast": round(mean("YHIGH") - mean("YLOW"), 1), "motion": round(mean("YDIF"), 2),
            "symmetry": round(max(0.0, 1 - mean("YAVG", m) / MIRROR_SCALE), 2) if m.get("YAVG") else None,
            "warm": round(sum(WARM_HUE[0] <= h <= WARM_HUE[1] for h in coloured) / len(coloured), 2) if coloured else None}


def _rule(rid, want, ok, seen="", fix="pipeline", soft=False, frame=None, got=""):
    """A rule result. seen: what is wrong when it fails; got: what was measured when it passes. ok None: couldn't
    measure (for the owner). soft: a failure goes to the owner to judge, not a finding."""
    verdict = "yes" if ok else ("unclear" if ok is None else "no")
    status = "" if ok else ("ask" if ok is None or soft else "open")
    return {"id": rid, "kind": "rule", "want": want, "verdict": verdict, "seen": (got or "As asked.") if ok else seen,
            "fix": fix, "status": status, "frame": frame[0] if frame else "", "frame_file": frame[1] if frame else ""}


def _frame(video, run_id, name, at):
    import comfy_runner as cr
    d = cr.RUNS / run_id / "frames"
    d.mkdir(parents=True, exist_ok=True)
    f = cr.grab_frame(video, d / f"rule_{name}_{at:.1f}s.png", max(0.0, at))
    if not f:
        return None
    try:
        rel = str(f.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        rel = str(f)
    return (f"{at:.1f} s", rel)


def needs_sound(sections):
    def has(k):
        t = (sections.get(k) or "").strip()
        return bool(t) and not t.lower().startswith("none")
    return has("sound") or has("music")


def clip_rules(src):
    """The rules for one take or film clip (src from comfy_runner.source_of)."""
    import fidelity
    video, rid = src.get("video"), src["run"]["id"]
    # a chained film clip is longer than the same seconds as a single take: go by the frames the run was built with
    frames = (src["run"].get("values") or {}).get("frames") or director.snap_length(src["seconds"])
    secs = frames / director.FPS
    w, h = SIZES.get(src.get("size") or "preview", SIZES["preview"])
    info = probe(video)
    out = [_rule("v.file", "The video file plays", info["ok"], info["error"] or "")]
    if not info["ok"]:
        return out
    d = info["duration"]
    out.append(_rule("v.length", f"It is {secs:.2f} s long, as asked (±{LENGTH_TOLERANCE} s)",
                     abs(d - secs) <= LENGTH_TOLERANCE, f"It is {d:.2f} s long.", got=f"{d:.2f} s."))
    out.append(_rule("v.size", f"The picture is {w}×{h} ({src.get('size') or 'preview'})",
                     (info["width"], info["height"]) == (w, h), f"The picture is {info['width']}×{info['height']}.", got=f"{w}×{h}."))
    out.append(_rule("v.fps", f"{director.FPS} frames a second", info["fps"] is not None and abs(info["fps"] - director.FPS) < 0.01,
                     f"{info['fps']} frames a second.", got=f"{director.FPS} fps."))
    s = scan(video, audio=info["audio"])
    shots = fidelity.shots_of(src["sections"].get("shot", ""), d)
    shot_at = lambda t: next((x for x in shots if x[1] <= t < x[2]), shots[-1] if shots else (1, 0, d, ""))
    if needs_sound(src["sections"]):
        if not info["audio"]:
            out.append(_rule("v.sound", "It has the sound the prompt asks for", False, "There is no sound track.", fix="render"))
        else:
            loud = s["mean_db"]
            out.append(_rule("v.sound", "It has the sound the prompt asks for (not silent)",
                             None if loud is None else loud > SILENT_DB,
                             f"The sound track is silent ({loud} dB)." if loud is not None else "Its loudness couldn't be measured.",
                             fix="render", got=f"Sound at {loud:.0f} dB on average." if loud is not None else ""))
    bad = [(a, b) for a, b in s["black"] if not DARK_WORDS.search(shot_at(a)[3])]
    ok_dark = [(a, b) for a, b in s["black"] if DARK_WORDS.search(shot_at(a)[3])]
    if bad or ok_dark:
        a, b = (bad or ok_dark)[0]
        out.append(_rule("v.black", f"No black stretch of {BLACK_MIN} s or more", False,
                         f"The picture is black from {a:.1f} s to {b:.1f} s" + (" (the shot asks for darkness: your call)." if not bad else "."),
                         fix="render", soft=not bad, frame=_frame(video, rid, "black", (a + b) / 2)))
    else:
        out.append(_rule("v.black", f"No black stretch of {BLACK_MIN} s or more", True))
    if s["frozen"]:
        a, b = s["frozen"][0]
        b = d if b is None else b
        still = bool(STILL_WORDS.search(shot_at(a)[3]))
        out.append(_rule("v.frozen", f"The picture keeps moving (no frozen stretch of {FREEZE_MIN} s or more)", False,
                         f"The picture stops moving from {a:.1f} s to {b:.1f} s" +
                         (" (the shot asks for stillness: your call)." if still else "."),
                         fix="prompt", soft=still, frame=_frame(video, rid, "frozen", (a + b) / 2)))
    else:
        out.append(_rule("v.frozen", f"The picture keeps moving (no frozen stretch of {FREEZE_MIN} s or more)", True))
    timed = [x for x in shots[1:] if 0.3 < x[1] < d - 0.3]
    if timed:
        missing = [x for x in timed if not any(abs(c - x[1]) <= CUT_WINDOW for c in s["cuts"])]
        want = "The shot changes when the prompt says: " + ", ".join(f"shot {x[0]} at {x[1]:.1f} s" for x in timed)
        if missing:
            x = missing[0]
            seen = (f"No cut near {', '.join(f'{m[1]:.1f} s (shot {m[0]})' for m in missing)}; "
                    f"cuts are at {', '.join(f'{c:.1f} s' for c in s['cuts']) or 'no point'}. "
                    "It may still change by a camera move: have a look.")
            out.append(_rule("v.cuts", want, False, seen, fix="prompt", soft=True, frame=_frame(video, rid, "cut", x[1] + 0.3)))
        else:
            out.append(_rule("v.cuts", want, True, got=f"Cuts at {', '.join(f'{c:.1f} s' for c in s['cuts'])}."))
    out += style_rules(src.get("style"), video, d, s["cuts"])
    return out


LOOK_WORDS = {   # (what it measures, how to say the number)
    "bright": ("brightness", lambda v: f"{v:.0f} of 255"),
    "sat": ("colour strength", lambda v: f"{v:.0f} (about 10 muted, 20 pastel, 40+ strong)"),
    "contrast": ("contrast between dark and light", lambda v: f"{v:.0f} of 255"),
    "motion": ("movement in the picture", lambda v: f"{v:.1f} (under 10 calm, over 12 busy)"),
    "symmetry": ("left-right symmetry", lambda v: f"{v:.2f} (1 a perfect mirror, about 0.1 ordinary footage)"),
    "warm": ("share of warm red, orange and yellow colour", lambda v: f"{v:.0%}"),
}


def _range_text(lo, hi, say):
    return (f"between {say(lo)} and {say(hi)}" if lo is not None and hi is not None
            else f"at least {say(lo)}" if lo is not None else f"at most {say(hi)}")


def style_rules(choice, video, duration, cuts):
    """The style's measured signature (styles.STYLES[...]['measure']): cut rate, symmetry, brightness, colour, contrast,
    calm or busy picture. Always soft: a number off the style goes to the owner, with what was measured."""
    s = (choice or {}).get("s")
    if not s or not s.get("measure"):
        return []
    m, out, name = s["measure"], [], s["name"]
    if "cuts_per_10s" in m:
        lo, hi = m["cuts_per_10s"]
        rate = len(cuts) * 10 / max(duration, 0.1)
        ok = (lo is None or rate >= lo) and (hi is None or rate <= hi)
        say = lambda v: f"{v:g} cuts per 10 s"
        out.append(_rule("st.pace", f"Style ({name}): the cutting pace is {_range_text(lo, hi, say)}", ok,
                         f"{len(cuts)} cut{'s' if len(cuts) != 1 else ''} in {duration:.1f} s ({rate:.1f} per 10 s).",
                         fix="prompt", soft=True, got=f"{rate:.1f} cuts per 10 s."))
    keys = [k for k in ("symmetry", "bright", "sat", "contrast", "motion", "warm") if k in m]
    if not keys:
        return out
    st = look_stats(video)
    for k in keys:
        what, say = LOOK_WORDS[k]
        lo, hi = m[k] if isinstance(m[k], (tuple, list)) else (m[k], None)
        v = (st or {}).get(k)
        ok = None if v is None else (lo is None or v >= lo) and (hi is None or v <= hi)
        out.append(_rule(f"st.{k}", f"Style ({name}): {what} {_range_text(lo, hi, say)}", ok,
                         f"Measured {say(v)}." if v is not None else "It couldn't be measured.",
                         fix="prompt", soft=True, got=f"Measured {say(v)}." if v is not None else ""))
    return out


def carry(new, old, fixed_round=False):
    """Rules are measured again on every check; keep the owner's call on a rule whose result didn't change. On a clip
    that already had its fix round, a rule that still fails is escalated (no third automatic round)."""
    before = {r["id"]: r for r in old or []}
    for r in new:
        o = before.get(r["id"])
        if o and o.get("verdict") == r["verdict"] and o.get("status") in ("dismissed", "ok", "agreed", "wrong"):
            r["status"] = o["status"]
            if o.get("note"):
                r["note"] = o["note"]
        elif fixed_round and r["status"] == "open" and r.get("fix") != "pipeline":
            r["status"] = "escalated"
        if o and o.get("status") in ("open", "agreed", "wrong", "escalated") and r["verdict"] == "yes":
            r["status"] = "fixed"                # it failed before and passes now
    return new


def film_rules(rec, srcs):
    """The rules for a joined film: every clip is there, and the join kept the length, the picture and the sound."""
    import comfy_runner as cr
    out = []
    missing = [s["clip"] for s in srcs if not s.get("video")]
    out.append(_rule("f.clips", "Every clip has a video", not missing,
                     f"No video for clip{'s' if len(missing) > 1 else ''} {', '.join(map(str, missing))}."))
    vids = [o for o in rec.get("outputs", []) if o.lower().endswith((".mp4", ".webm", ".mov"))]
    film = cr.RUNS / rec["id"] / vids[0] if vids else None
    info = probe(film)
    out.append(_rule("f.file", "The joined film plays", info["ok"], info["error"]))
    if not info["ok"] or missing:
        return out
    clips = [probe(s["video"]) for s in srcs]
    total = sum(c["duration"] or 0 for c in clips)
    how = "its clips together"
    if rec.get("chain"):            # a chained film's clips overlap, and the join plays each overlap once
        total = sum(kept for _, kept in cr.chain_cuts([round((c["duration"] or 0) * director.FPS) for c in clips])) / director.FPS
        how = "its clips joined, each overlap playing once"
    out.append(_rule("f.length", f"The film is as long as {how} ({total:.1f} s, ±{FILM_TOLERANCE} s)",
                     abs(info["duration"] - total) <= FILM_TOLERANCE, f"The film is {info['duration']:.1f} s long.", got=f"{info['duration']:.1f} s."))
    w, h = SIZES.get(rec.get("values", {}).get("size") or "preview", SIZES["preview"])
    out.append(_rule("f.size", f"The film is {w}×{h} at {director.FPS} frames a second",
                     (info["width"], info["height"]) == (w, h) and info["fps"] is not None and abs(info["fps"] - director.FPS) < 0.01,
                     f"The film is {info['width']}×{info['height']} at {info['fps']} frames a second.", got=f"{w}×{h}, {director.FPS} fps."))
    with_sound = [s["clip"] for s, c in zip(srcs, clips) if c["audio"]]
    if with_sound:
        out.append(_rule("f.sound", "The film kept the sound of its clips", info["audio"],
                         f"The film has no sound, though clip{'s' if len(with_sound) > 1 else ''} "
                         f"{', '.join(map(str, with_sound))} {'have' if len(with_sound) > 1 else 'has'} sound "
                         "(the join drops all sound when one clip has none)."))
    # the joins: black where clips meet (each clip's own black is its own rule)
    s = scan(film, audio=False)
    edges, t = [], 0.0
    for c in clips[:-1]:
        t += c["duration"] or 0
        edges.append(t)
    at_join = [(a, b) for a, b in s["black"] if any(a - 0.3 <= e <= b + 0.3 for e in edges)]
    if at_join:
        a, b = at_join[0]
        out.append(_rule("f.joins", "The clips join without a black gap", False,
                         f"Black from {a:.1f} s to {b:.1f} s, where two clips meet.", fix="pipeline",
                         frame=_frame(film, rec["id"], "join", (a + b) / 2)))
    else:
        out.append(_rule("f.joins", "The clips join without a black gap", True))
    return out
