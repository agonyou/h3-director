"""Reference Studio: change a reference picture with the stills model, and manage what it makes.

A change redraws the picture (Qwen-Image 2.1 draws from references; it does not edit in place): <image1> is the picture
to change, <image2> the one a face, the clothes or a place is taken from. What it makes are ordinary still runs that
carry a "refmake" record, so they wait in the shared queue and show in Results like any still.

Nothing is overwritten. A variant that is kept is copied into uploads/ and joins the picture's family in the asset
library (assets.json: root = the family's first picture, how = what was changed), as a new version. Variants that are
not kept stay as runs until they are deleted, which moves them to runs/_trash; the trash can put them back.
"""
import json
import os
import pathlib
import re
import shutil
import time

import assets

KINDS = ("face", "clothes", "place", "view", "free")
KEEP = (("face", "face and markings"), ("body", "body and pose"), ("clothes", "clothes"), ("place", "place and light"),
        ("framing", "framing"))
KEEP_DEFAULT = {"face": ("body", "clothes", "place", "framing"), "clothes": ("face", "body", "place", "framing"),
                "place": ("face", "body", "clothes", "framing"), "view": ("face", "body", "clothes"),
                "free": ("face", "body", "clothes", "place", "framing")}
VIEWS = {"front": ("Front", "seen from the front, facing the camera"),
         "side": ("Side", "seen from the side, in profile"),
         "back": ("Back", "seen from behind"),
         "close": ("Face close-up", "a close-up of the face and head, facing the camera")}
TRASH = "_trash"


def cr():
    import comfy_runner
    return comfy_runner


def _abs(p):
    p = pathlib.Path(str(p))
    return p if p.is_absolute() else cr().ROOT / p


def name_of(r):
    """What the prompt calls a picture: its role, else the first label, else 'the picture'."""
    return (r.get("role") or "").strip() or (r.get("labels") or "").split(",")[0].strip() or "the picture"


def about(path):
    """A picture as a reference: what the library knows about it."""
    known = assets.load().get(assets.key(_abs(path))) or {}
    return {"path": cr().rel_path(_abs(path)), "kind": "image", "role": known.get("role", ""),
            "labels": known.get("labels", ""), "name": pathlib.Path(str(path)).name}


# ---------------------------------------------------------------- the words
def prompts(d, base, donor):
    """[(prompt, how, label)]: one per picture to make. d: kind, keep [ids], views [ids], text, count, prompt (the
    user's own wording, for anything but views)."""
    kind = d.get("kind")
    if kind not in KINDS:
        raise ValueError("Pick what to change")
    keep = d.get("keep")
    keep = KEEP_DEFAULT[kind] if keep is None else keep
    kept = [label for k, label in KEEP if k in keep]
    donors = donor if isinstance(donor, list) else [donor] if donor else []
    b, dn = name_of(base), name_of(donors[0]) if donors else ""
    tags = [f"<image{i + 2}>" for i in range(len(donors))]
    # several pictures of the one thing to take: the model is told they show the same face, outfit or place
    img = tags[0] if len(tags) == 1 else f"{', '.join(tags[:-1])} and {tags[-1]}" if tags else ""
    same = "" if len(tags) < 2 else {"face": " (the same face in each, from different sides: draw that one face)",
                                     "clothes": " (the same outfit in each)", "place": " (the same place in each)"}.get(kind, "")
    keep_line = f"Keep exactly as in <image1>: {', '.join(kept)}." if kept else "Keep nothing fixed from <image1>."
    count = max(1, min(int(d.get("count", 1)), 8))
    if kind == "view":
        views = [v for v in (d.get("views") or []) if v in VIEWS]
        if not views:
            raise ValueError("Pick at least one view")
        return [(f"Redraw <image1> ({b}) on a plain grey background, {VIEWS[v][1]}"
                 f"{'' if v == 'close' else ', the full body in frame'}.\n{keep_line}\nOne figure, nobody else.",
                 f"View: {VIEWS[v][0].lower()}", VIEWS[v][0]) for v in views]
    if kind in ("face", "clothes", "place") and not donor:
        raise ValueError({"face": "Pick whose face to use", "clothes": "Pick the picture with the clothes",
                          "place": "Pick the picture of the place"}[kind])
    if kind == "free" and not (d.get("text") or "").strip() and not (d.get("prompt") or "").strip():
        raise ValueError("Say what should be different")
    text = {
        "face": f"Redraw <image1> ({b}).\n{keep_line}\nReplace only the face and head with the face from {img} ({dn}){same}. "
                "One figure, nobody else.",
        "clothes": f"Redraw <image1> ({b}).\n{keep_line}\nDress it in the clothes from {img} ({dn}){same}, sized to fit. "
                   "One figure, nobody else.",
        "place": f"Redraw <image1> ({b}).\n{keep_line}\nPut it in the place from {img} ({dn}){same}, with that place's light "
                 "falling on it.",
        "free": f"Redraw <image1> ({b}).\n{keep_line}\nChange only: {(d.get('text') or '').strip()}",
    }[kind]
    how = {"face": f"Face from {dn}", "clothes": f"Clothes from {dn}", "place": f"Place from {dn}",
           "free": (d.get("text") or "In your words").strip()[:60]}[kind]
    if (d.get("prompt") or "").strip():
        text = d["prompt"].strip()
    return [(text, how, f"Variant {i + 1}") for i in range(count)]


def shape_of(path, kind):
    """The still size nearest the picture's own shape (a view sheet: tall, a close-up: square)."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
    except Exception:
        return "square"
    return "wide" if w / h > 1.2 else "tall" if w / h < 0.84 else "square"


BUILD_ORDER = ("face", "clothes", "place")       # then the views: each step redraws the result of the one before
STEP_PICS = 6                                    # pictures one step can take from (plus the one it redraws)
BUILD_FILE = "character_reference_build.json"    # the last build's workflow, in workflows/api/ for ComfyUI


def build_plan(d, base, donors):
    """[(kind, prompt, how, label, donor or None, view id or None)] for a character build: the steps that are on, in
    BUILD_ORDER, then one picture per view. d["steps"]: {kind: donor path}; d["views"]: [ids]."""
    plan = []
    for kind in BUILD_ORDER:
        if kind in donors:
            p, how, _ = prompts({"kind": kind, "count": 1}, base, donors[kind])[0]
            plan.append((kind, p, how, {"face": "Face", "clothes": "Clothes", "place": "Place"}[kind], donors[kind], None))
    views = [v for v in (d.get("views") or []) if v in VIEWS]
    if views:
        # the views show the character alone: the place of an earlier step stays in that step's own picture
        for p, how, label in prompts({"kind": "view", "views": views}, base, None):
            plan.append(("view", p, how, label, None, views[len([x for x in plan if x[0] == "view"])]))
    if not plan:
        raise ValueError("Turn on at least one step: a face, clothes, a place, or views")
    return plan


def build_graph(comfy, base, plan, shape, fast, prefix, cache):
    """One ComfyUI workflow for the whole build. The models load once; step 1 redraws the base picture, every later
    step redraws the picture the step before it made (<image1>) with its own second picture (<image2>), and each view
    is drawn from the last step's picture. Every step saves its picture (…_s1_face, …_s2_clothes, …_v_front)."""
    import director
    g = director.build_still_graph(comfy, [base], "x", shape, fast, None, prefix, cache)
    if sum(1 for n in g.values() if n.get("class_type") == "LoadImage") != 1:
        raise ValueError("The stills model would leave the picture out: pick another one")
    sampler, encode = g.pop("8")["inputs"], g.pop("5")["inputs"]
    for k in ("6", "9", "10"):
        g.pop(k)
    source = ["201", 0]                              # the picture each step redraws: the base, then the last result

    def load(r, node, n=2):
        p = str(pathlib.Path(r["path"]).resolve())
        if p not in cache:
            cache[p] = comfy.upload(pathlib.Path(p))
        g[node] = {"class_type": "LoadImage", "inputs": {"image": cache[p]}, "_meta": {"title": f"<image{n}> {name_of(r)}"}}
        return [node, 0]

    def step(n, tag, prompt, src, donor, size):
        import random
        w, h = director.STILL_SIZES[size]
        b = 1000 + n * 10
        enc = {"clip": encode["clip"], "vae": encode["vae"], "prompt": prompt, "negative_prompt": "",
               "resolution": encode["resolution"], "images.image_1": src}
        for j, r in enumerate(donor or []):
            enc[f"images.image_{j + 2}"] = load(r, str(b + 5 + j), j + 2)
        g[str(b)] = {"class_type": "TextEncodeQwenImage21", "inputs": enc, "_meta": {"title": f"{tag}: the words"}}
        g[str(b + 1)] = {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}}
        g[str(b + 2)] = {"class_type": "KSampler", "_meta": {"title": tag},
                         "inputs": {**sampler, "positive": [str(b), 0], "negative": [str(b), 1],
                                    "latent_image": [str(b + 1), 0], "seed": random.randint(1, 2**31 - 1)}}
        g[str(b + 3)] = {"class_type": "VAEDecode", "inputs": {"samples": [str(b + 2), 0], "vae": encode["vae"]}}
        g[str(b + 4)] = {"class_type": "SaveImage", "_meta": {"title": f"SAVE {tag}"},
                         "inputs": {"images": [str(b + 3), 0], "filename_prefix": f"{prefix}_{tag}"}}
        return [str(b + 3), 0]

    # The views are drawn from the character as the face and clothes steps left it, not from the place step: a place's
    # coloured light on the character would carry into every view (a bar's warm light turned a grey dog brown).
    n, character = 0, source
    for kind, prompt, how, label, donor, view in plan:
        n += 1
        if kind == "view":
            step(n, f"v{n}_{view}", prompt, character, None, "square" if view == "close" else "tall")
        else:
            source = step(n, f"s{n}_{kind}", prompt, source, donor, shape)
            if kind != "place":
                character = source
    return g


def make_build(comfy, d, cache, owner, base):
    """A character build as ONE run: face, then clothes, then place, then the views, each from the result before."""
    c = cr()
    donors = {}
    for kind, paths in (d.get("steps") or {}).items():
        paths = [paths] if isinstance(paths, str) else list(paths or [])
        if kind not in BUILD_ORDER or not paths:
            continue
        if len(paths) > STEP_PICS:
            raise ValueError(f"A step takes at most {STEP_PICS} pictures")
        donors[kind] = []
        for path in paths:
            r = {**about(path), "path": str(c.live_path(_abs(path)))}
            if not pathlib.Path(r["path"]).is_file():
                raise ValueError(f"{name_of(r)}: the picture is not on the PC any more")
            donors[kind].append(r)
    plan = build_plan(d, base, donors)
    words = [f"Step {i + 1} · {p[3]}\n{p[1]}" for i, p in enumerate(plan)]
    if d.get("preview"):
        return {"prompts": words, "runs": []}
    fast = d.get("fast", True) is not False
    shape = d.get("shape") or shape_of(base["path"], "build")
    name = re.sub(r"[^\w-]+", "_", name_of(base)).strip("_")[:30] or "ref"
    g = build_graph(comfy, base, plan, shape, fast, f"director/{name}_build", cache)
    stages = [{"tag": f"v{i + 1}_{p[5]}" if p[0] == "view" else f"s{i + 1}_{p[0]}", "kind": p[0], "label": p[3],
               "how": " + ".join(x[2] for x in plan[:i + 1] if x[0] not in ("view", "place" if p[0] == "view" else ""))
                      + (f" · {p[3].lower()} view" if p[0] == "view" else "")} for i, p in enumerate(plan)]
    for s in stages:
        s["how"] = s["how"].lstrip(" ·").strip() or "View"
    rec = c.new_waiting_run(g, f"{name}_build", owner, kind="still",
                            values={"seed": 0, "size": shape, "fast": fast, "steps": len(plan)},
                            estimate_min=(0.3 if fast else 0.7) * len(plan) + 0.2,
                            still={"name": name, "shape": shape, "fast": fast, "prompt": "\n\n".join(words), "seed": "random",
                                   "from": "prompt", "refs": [{"path": c.rel_path(r["path"]), "kind": "image",
                                                               "role": r.get("role", ""), "labels": r.get("labels", ""),
                                                               "looks": "", "name": r.get("name", "")}
                                                              for r in [base, *sum(donors.values(), [])]]},
                            refmake={"base": c.rel_path(base["path"]), "root": family_root(base["path"]), "kind": "build",
                                     "how": " + ".join(p[2] for p in plan if p[0] != "view") or "Views", "label": "Build",
                                     "role": base.get("role", ""), "labels": base.get("labels", ""), "stages": stages})
    (c.RUNS / rec["id"] / "prompt.txt").write_text("\n\n".join(words), encoding="utf8")
    try:                                             # the same workflow where ComfyUI and "From a saved workflow" find it
        out = c.ROOT / "workflows" / "api" / BUILD_FILE
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(g, indent=2), encoding="utf8")
    except OSError:
        pass
    return {"prompts": words, "runs": [rec["id"]]}


def make(comfy, d, cache, owner=""):
    """Queue the variants. d: base (path), donor (path), kind, keep, views, text, count, fast, prompt.
    kind 'build': steps {face/clothes/place: donor path} and views, as one chained workflow (make_build).
    preview: only the words. Returns {"prompts": [...], "runs": [ids]}."""
    import director
    c = cr()
    if not d.get("base"):
        raise ValueError("Pick the picture to change")
    if d.get("kind") == "build":
        base = {**about(d["base"]), "path": str(c.live_path(_abs(d["base"])))}
        if not pathlib.Path(base["path"]).is_file():
            raise ValueError(f"{name_of(base)}: the picture is not on the PC any more")
        return make_build(comfy, d, cache, owner, base)
    base = {**about(d["base"]), "path": str(c.live_path(_abs(d["base"])))}
    donor = {**about(d["donor"]), "path": str(c.live_path(_abs(d["donor"])))} if d.get("donor") else None
    for r in (base, donor):
        if r and not pathlib.Path(r["path"]).is_file():
            raise ValueError(f"{name_of(r)}: the picture is not on the PC any more")
    needs_donor = d.get("kind") in ("face", "clothes", "place")
    todo = prompts(d, base, donor if needs_donor else None)
    if d.get("preview"):
        return {"prompts": [t[0] for t in todo], "runs": []}
    pics = [base] + ([donor] if needs_donor else [])
    fast = d.get("fast", True) is not False
    root = family_root(base["path"])
    name = re.sub(r"[^\w-]+", "_", name_of(base)).strip("_")[:30] or "ref"
    runs = []
    for prompt, how, label in todo:
        shape = d.get("shape") or ("square" if label == VIEWS["close"][0] else "tall" if d["kind"] == "view"
                                   else shape_of(base["path"], d["kind"]))
        g = director.build_still_graph(comfy, pics, prompt, shape, fast, None, f"director/{name}_ref", cache)
        if sum(1 for n in g.values() if n.get("class_type") == "LoadImage") != len(pics):
            raise ValueError("The stills model would leave one of the two pictures out (its notes say it shows several "
                             "of the character): pick another picture")
        seed = g["8"]["inputs"]["seed"]
        still_refs = [{"path": c.rel_path(r["path"]), "kind": "image", "role": r.get("role", ""),
                       "labels": r.get("labels", ""), "looks": "", "name": r.get("name", "")} for r in pics]
        rec = c.new_waiting_run(g, f"{name}_ref", owner, kind="still",
                                values={"seed": seed, "size": shape, "fast": fast}, estimate_min=0.4 if fast else 0.8,
                                still={"name": name, "shape": shape, "fast": fast, "prompt": prompt, "seed": seed,
                                       "from": "prompt", "refs": still_refs},
                                refmake={"base": c.rel_path(base["path"]), "root": root, "kind": d["kind"], "how": how,
                                         "label": label, "donor": c.rel_path(donor["path"]) if needs_donor else "",
                                         "role": base.get("role", ""), "labels": base.get("labels", "")})
        (c.RUNS / rec["id"] / "prompt.txt").write_text(prompt, encoding="utf8")
        runs.append(rec["id"])
    return {"prompts": [t[0] for t in todo], "runs": runs}


# ---------------------------------------------------------------- families and versions
def family_root(path):
    """The key of the first picture of this picture's family (itself, when it was never made from another)."""
    k = assets.key(_abs(path))
    return (assets.load().get(k) or {}).get("root") or k


GROUPS = ("who", "place", "thing")


def group_of(r):
    import director
    if r.get("group") in GROUPS:                      # said by the person: beats any guess from the words
        return r["group"]
    if director.is_place(r):
        return "place"
    head = ((r.get("labels") or "").split(",")[0] + " " + (r.get("role") or "")).strip()
    if director.CLOTHES.search(head) or re.match(r"\s*(thing|prop|object|vehicle|bike|car|logo|item)\b", head, re.I):
        return "thing"
    return "who"


def library(extra=(), see=None):
    """Every picture the library knows (and `extra` paths, e.g. the open draft's), as families of versions."""
    c = cr()
    data = dict(assets.load())
    for p in extra:
        data.setdefault(assets.key(_abs(p)), {"kind": "image"})
    fams = {}
    for k, v in data.items():
        if (v.get("kind") or "image") != "image":
            continue
        f = c.ROOT / k
        if not f.is_file() or f.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            continue
        if see and not see(f):                        # someone else's picture
            continue
        fams.setdefault(v.get("root") or k, []).append((k, v, f))
    out = []
    for root, members in fams.items():
        members.sort(key=lambda m: (m[0] != root, m[1].get("made") or 0, m[0]))
        vs = []
        for i, (k, v, f) in enumerate(members):
            original = k == root
            vs.append({"path": c.rel_path(f), "key": k, "how": v.get("how") or ("The first picture" if original else ""),
                       "name": v.get("vname") or ("Original" if original else f"Version {i + 1}"),
                       "made": v.get("made") or f.stat().st_mtime, "role": v.get("role", ""), "labels": v.get("labels", "")})
        head = next((m[1] for m in reversed(members) if m[1].get("role") or m[1].get("labels")), members[0][1])
        r = {"role": head.get("role", ""), "labels": head.get("labels", "")}
        said = next((m[1]["group"] for m in reversed(members) if m[1].get("group") in GROUPS), "")
        out.append({"root": root, **r, "group": group_of({**r, "group": said}), "said": said, "versions": vs,
                    "newest": max(v["made"] for v in vs)})
    out.sort(key=lambda f: -f["newest"])
    return out


def made(owner="", everyone=False):
    """What the Studio made that is not sorted yet: variants waiting, rendering, done (not kept) or failed."""
    c = cr()
    out = []
    for r in c.load_runs(300):
        m = r.get("refmake")
        if not m or m.get("kept") or r.get("status") == "cancelled":
            continue
        if not everyone and c.name_key(r.get("owner") or "") != c.name_key(owner or ""):
            continue
        item = {"id": r["id"], "key": r["id"], "file": "", "status": r.get("status"), "error": r.get("error", ""),
                "at": r.get("queued_at"), "owner": r.get("owner", ""), "img": "",
                **{k: m.get(k, "") for k in ("base", "root", "kind", "how", "label", "role")}}
        pics = [o for o in r.get("outputs", []) if re.search(r"\.(png|jpe?g|webp)$", o, re.I) and o != SHEET]
        if m.get("stages") and r.get("status") == "done":         # a build: one entry per picture it made, in step order
            kept = m.get("kept_files") or {}
            for n, s in enumerate(m["stages"], 1):
                o = next((o for o in pics if f"_{s['tag']}_" in o), None)
                if o and o not in kept:
                    out.append({**item, "key": f"{r['id']}|{o}", "file": o, "img": f"runs/{r['id']}/{o}",
                                "label": f"Step {n} · {s['label']}", "how": s["how"], "build": len(m["stages"])})
            continue
        if m.get("stages"):
            item.update(label=f"Build · {len(m['stages'])} steps", build=len(m["stages"]))
        out.append({**item, "img": f"runs/{r['id']}/{pics[0]}" if pics else ""})
    return out


def keep(rid, mode="version", owner="", file=""):
    """A variant becomes a picture of the library: mode 'version' joins the family it was made from; 'own' starts a
    family of its own. The file is copied into uploads/, so deleting the run later breaks nothing."""
    c = cr()
    rec = c.read_run(pathlib.Path(rid).name)
    m = rec.get("refmake")
    if not m:
        raise ValueError("That was not made in the Reference Studio")
    file = pathlib.Path(file).name if file else ""
    stage = next((s for s in m.get("stages") or [] if f"_{s['tag']}_" in file), None)
    if m.get("kept") or (file and file in (m.get("kept_files") or {})):
        return {"path": m.get("kept") or m["kept_files"][file], "already": True}
    img = next((o for o in rec.get("outputs", []) if re.search(r"\.(png|jpe?g|webp)$", o, re.I)
                and (o == file if m.get("stages") else True)), None)
    if rec.get("status") != "done" or not img:
        raise ValueError("It has no picture yet")
    src = c.RUNS / rec["id"] / img
    body = src.read_bytes()
    dst = c.same_upload(body)
    if dst is None:
        c.UPLOADS.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w.-]", "_", img)
        dst = c.UPLOADS / f"{time.strftime('%Y%m%d-%H%M%S')}_{safe}"
        dst.write_bytes(body)
    key = assets.key(dst)
    how, role = (stage or m).get("how", ""), m.get("role", "")
    if mode == "own" and role and how:                # its own reference: not a tenth picture with the same name
        role = f"{role} · {how}"[:200]
    assets.update(dst, owner, kind="image", role=role, labels=m.get("labels", ""), how=how,
                  root=m.get("root") if mode == "version" else key, run=rec["id"], made=time.time())
    if m.get("stages"):                               # a build is sorted once every picture of it is kept
        kept = {**(m.get("kept_files") or {}), img: c.rel_path(dst)}
        rec["refmake"] = {**m, "kept_files": kept}
    else:
        rec["refmake"] = {**m, "kept": c.rel_path(dst), "kept_as": mode}
    c.save_run(rec)
    return {"path": c.rel_path(dst), "root": m.get("root") if mode == "version" else key}


def combine(into, roots, owner=""):
    """Several references become one: every picture of `roots` joins the family `into` as a version of it, under its
    name. Nothing is deleted or moved; drafts and films keep the files they use."""
    c = cr()
    data = assets.load()
    into = assets.key(_abs(into))
    into = (data.get(into) or {}).get("root") or into
    if not (c.ROOT / into).is_file():
        raise ValueError("That reference is gone")
    roots = {assets.key(_abs(r)) for r in roots} - {into}
    head = data.get(into) or {}
    n = 0
    for k, v in list(data.items()):
        if (v.get("root") or k) in roots and (c.ROOT / k).is_file():
            f = c.ROOT / k
            assets.update(f, owner, root=into, role=head.get("role", v.get("role", "")), made=v.get("made") or f.stat().st_mtime,
                          how=v.get("how") or "Was its own reference", vname=v.get("vname") or None,
                          group=head.get("group") or v.get("group") or None)
            n += 1
    for r in roots:                                   # one that was only on this device (no entry yet)
        if r not in data and (c.ROOT / r).is_file():
            assets.update(c.ROOT / r, owner, kind="image", root=into, role=head.get("role", ""),
                          made=(c.ROOT / r).stat().st_mtime, how="Was its own reference")
            n += 1
    return {"root": into, "joined": n}


def drafts_using(path):
    """Whose open draft holds this picture."""
    c = cr()
    want = assets.key(_abs(path))
    who = []
    files = [c.DRAFTS / "current.json", *c.DRAFTS.glob("people/*/current.json")] if c.DRAFTS.exists() else []
    for f in files:                                     # drafts/people/<name>/, and drafts/ from before names
        try:
            d = json.loads(f.read_text(encoding="utf8"))
        except (OSError, ValueError):
            continue
        if any(assets.key(_abs(r.get("path", ""))) == want for r in (d.get("refs") or []) if r.get("path")):
            name = f.parent / "name.txt"
            who.append(name.read_text(encoding="utf8").strip() if name.is_file() else "the PC")
    return who


def forget(path, owner=""):
    """Delete one version: its file moves to uploads/_trash (with what was known about it) and it leaves the library.
    Refused while a draft still uses it."""
    c = cr()
    f = _abs(path).resolve()
    if not f.is_relative_to(c.UPLOADS.resolve()) or not f.is_file():
        raise ValueError("Only pictures in the library can be deleted here")
    who = drafts_using(f)
    if who:
        raise ValueError(f"It is in the open draft of {', '.join(who)}: switch that draft to another version first")
    trash = c.UPLOADS / TRASH
    trash.mkdir(parents=True, exist_ok=True)
    dst = trash / f.name
    if dst.exists():
        dst = trash / f"{time.strftime('%Y%m%d-%H%M%S')}_{f.name}"
    known = assets.load().get(assets.key(f))
    try:
        os.rename(f, dst)
    except OSError as e:
        raise ValueError("The picture is open in another program: close it and delete again") from e
    assets.remove(f)
    dst.with_name(dst.name + ".json").write_text(json.dumps({"path": c.rel_path(f), "at": time.time(), "by": owner,
                                                               "known": known}, indent=1), encoding="utf8")
    return {"deleted": c.rel_path(f)}


def forget_many(roots, owner="", see=None):
    """Delete whole references (every version of each family in `roots`), each all-or-nothing: a reference with a
    version in someone's open draft, or one that is not yours or not in the library folder, is left whole and named
    in "skipped". Files go to uploads/_trash like forget()."""
    c = cr()
    want = {assets.key(_abs(r)) for r in roots}
    fams, done, skipped = {}, [], []
    for k, v in assets.load().items():
        if (v.get("root") or k) in want and (v.get("kind") or "image") == "image" and (c.ROOT / k).is_file():
            fams.setdefault(v.get("root") or k, []).append(c.ROOT / k)
    for r in want - set(fams):                        # one the library has no entry for (only on this device)
        if (c.ROOT / r).is_file():
            fams[r] = [c.ROOT / r]
    for root, files in fams.items():
        why = ""
        if see and not all(see(f) for f in files):
            why = "not all of its pictures are yours"
        elif not all(f.resolve().is_relative_to(c.UPLOADS.resolve()) for f in files):
            why = "it has a picture outside the library folder"
        else:
            who = sorted({n for f in files for n in drafts_using(f)})
            if who:
                why = f"it is in the open draft of {', '.join(who)}"
        if why:
            skipped.append({"root": root, "why": why})
            continue
        try:
            for f in files:
                forget(f, owner)
            done.append(root)
        except ValueError as e:
            skipped.append({"root": root, "why": str(e)})
    return {"deleted": done, "skipped": skipped}


def uses(root):
    """The takes, stills and films made with any version of this family: [{id, title, kind, version, clips}]."""
    import director
    c = cr()
    fam = next((f for f in library() if f["root"] == root), None)
    names = {v["key"]: v["name"] for v in fam["versions"]} if fam else {root: "Original"}
    out = []
    for r in c.load_runs(400):
        if r.get("film") or r.get("status") in ("error", "cancelled") or r.get("refmake"):
            continue
        d = r.get("director") or r.get("still") or {}
        hit = next((assets.key(_abs(x["path"])) for x in d.get("refs") or [] if x.get("path")
                    and assets.key(_abs(x["path"])) in names), None)
        if not hit:
            continue
        clips = ""
        if r.get("kind") == "film":
            nos = [i + 1 for i, cl in enumerate(d.get("clips") or [])
                   if cl.get("refs") is None or any(director.path_key(_abs(p)) == director.path_key(c.ROOT / hit)
                                                    for p in cl.get("refs") or [])]
            clips = ("All clips" if len(nos) == len(d.get("clips") or []) else
                     "Clip" + ("s " if len(nos) != 1 else " ") + ", ".join(map(str, nos))) if nos else "In the film's library"
        out.append({"id": r["id"], "title": (r.get("workflow") or "").replace("_", " "), "kind": r.get("kind"),
                    "version": names[hit], "clips": clips, "owner": r.get("owner", ""), "at": r.get("queued_at")})
    return out[:30]


SHEET = "contact_sheet.jpg"


def sheet(rid):
    """A contact sheet of everything a run made (the picture it started from first), each tile with its step: one file
    to look over or hand to someone. Made on demand, into the run folder."""
    from PIL import Image, ImageDraw, ImageFont
    try:
        font = ImageFont.truetype("arial.ttf", 18)
    except OSError:
        font = ImageFont.load_default()
    c = cr()
    rec = c.read_run(pathlib.Path(rid).name)
    m = rec.get("refmake") or {}
    tiles = []
    base = c.live_path(_abs(m["base"])) if m.get("base") else None
    if base and pathlib.Path(base).is_file():
        tiles.append((pathlib.Path(base), "Start"))
    stages = m.get("stages") or []
    pics = [o for o in rec.get("outputs", []) if o != SHEET and re.search(r"\.(png|jpe?g|webp)$", o, re.I)]
    order = lambda o: next((i for i, s in enumerate(stages) if f"_{s['tag']}_" in o), len(stages))
    for o in sorted(pics, key=order):                 # in step order, not the order ComfyUI happened to save them
        s = stages[order(o)] if order(o) < len(stages) else None
        tiles.append((c.RUNS / rec["id"] / o, s["label"] if s else m.get("label") or "Result"))
    if len(tiles) < 2:
        raise ValueError("Nothing to put on a sheet yet")
    T, PAD, CAP = 384, 12, 26
    cols = min(4, len(tiles))
    rows = -(-len(tiles) // cols)
    img = Image.new("RGB", (cols * (T + PAD) + PAD, rows * (T + CAP + PAD) + PAD), (15, 16, 20))
    draw = ImageDraw.Draw(img)
    for i, (p, label) in enumerate(tiles):
        x, y = PAD + (i % cols) * (T + PAD), PAD + (i // cols) * (T + CAP + PAD)
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((T, T))
            img.paste(im, (x + (T - im.width) // 2, y + (T - im.height) // 2))
        draw.text((x + 2, y + T + 4), label, fill=(236, 236, 241), font=font)
    dst = c.RUNS / rec["id"] / SHEET
    img.save(dst, quality=90)
    return dst


# ---------------------------------------------------------------- the trash
def trash_list(owner="", everyone=False, unowned=False):
    """Deleted runs that can be put back, newest first."""
    c = cr()
    out = []
    for f in (c.RUNS / TRASH).glob("*/deleted.json") if (c.RUNS / TRASH).exists() else []:
        try:
            info = json.loads(f.read_text(encoding="utf8"))
            rec = json.loads((f.parent / info["id"] / "run.json").read_text(encoding="utf8"))
        except (OSError, ValueError, KeyError):
            continue
        whose = c.name_key(rec.get("owner") or "")
        if not everyone and whose != c.name_key(owner or "") and not (unowned and not whose):
            continue
        img = next((o for o in rec.get("outputs", []) if re.search(r"\.(png|jpe?g|webp)$", o, re.I)), None)
        out.append({"trash": f.parent.name, "id": info["id"], "at": info.get("at"), "kind": rec.get("kind") or "run",
                    "title": (rec.get("workflow") or "").replace("_", " "), "owner": rec.get("owner", ""),
                    "how": (rec.get("refmake") or {}).get("how", ""),
                    "img": f"runs/{TRASH}/{f.parent.name}/{info['id']}/{img}" if img else ""})
    out.sort(key=lambda x: -(x["at"] or 0))
    return out


def restore(name):
    """Put a deleted run (and the clips and chain latents that went with it) back where it was."""
    c = cr()
    trash = c.RUNS / TRASH / pathlib.Path(name).name
    try:
        info = json.loads((trash / "deleted.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        raise ValueError("That is not in the trash any more")
    back = []
    with c._q_lock:
        try:
            for p in info.get("moved", []):
                if (trash / p).is_dir():
                    if (c.RUNS / p).exists():
                        raise ValueError("A run with that name is in the list already")
                    os.rename(trash / p, c.RUNS / p)
                    back.append(p)
        except OSError as e:
            for p in back:
                os.rename(c.RUNS / p, trash / p)
            raise ValueError("A file of it is open: close it and try again") from e
        at = info.get("chain_at")
        if at and info.get("chain") and pathlib.Path(at).is_dir():
            dst = c.COMFY_DIR / "output" / info["chain"]
            if not dst.exists():
                try:
                    os.rename(at, dst)
                except OSError:
                    pass
        shutil.rmtree(trash, ignore_errors=True)
    return {"restored": info["id"], "runs": back}
