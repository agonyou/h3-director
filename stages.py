"""Where a draft is in its work stream, and publishing.

A draft is one person's own work. The author marks it complete; the reviewer (the Director's owner, named in
drafts/reviewers.txt) accepts it or sends it back with a note; an accepted draft is published as a numbered version
that everyone can start from. Editing a completed or accepted draft takes it back to Draft by itself (the server
compares its content with what was marked complete), so what was accepted is always exactly what gets published.

    draft --complete--> complete --accept--> accepted --publish--> published
      ^  \--hold--> hold          \--send_back--> draft (with the reviewer's note)
      |              \--resume--> draft
      +---- reopen (complete, accepted, hold, published: a new version; the published one stays live)

The stage fields (status, version, stage_log, frozen) belong to the server: what a page sends for them is ignored.
"""
import hashlib
import json
import re
import time

STATES = ("draft", "hold", "complete", "accepted", "published")
LABEL = {"draft": "Draft", "hold": "On hold", "complete": "Complete · waiting for review", "accepted": "Accepted",
         "published": "Published"}
# action: (from states, to state, who may: author / reviewer / either)
ACTIONS = {
    "complete": ({"draft"}, "complete", "author"),
    "hold": ({"draft"}, "hold", "author"),
    "resume": ({"hold"}, "draft", "author"),
    "reopen": ({"complete", "accepted", "hold", "published"}, "draft", "author"),
    "accept": ({"complete"}, "accepted", "reviewer"),
    "send_back": ({"complete"}, "draft", "reviewer"),
    "publish": ({"accepted"}, "published", "either"),
}
SERVER_KEYS = ("status", "version", "stage_log", "frozen")
CONTENT_KEYS = ("refs", "idea", "sections", "film", "pmode")


def content_hash(d):
    """What the work is: references (with their labels), idea, prompt sections, film clips, mode, still prompt."""
    c = {k: d.get(k) for k in CONTENT_KEYS}
    c["still"] = (d.get("still") or {}).get("prompt", "")
    return hashlib.sha256(json.dumps(c, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def status_of(d):
    return (d or {}).get("status") or "draft"


def fresh():
    """The stage fields of a new draft (Start new)."""
    return {"status": "draft", "version": 1, "stage_log": [], "frozen": ""}


def merge(new, old, fresh_start=False):
    """A draft a page saved, with the stage fields kept from the server's copy. A completed or accepted draft whose
    content changed goes back to Draft, logged."""
    out = {k: v for k, v in (new or {}).items() if k not in SERVER_KEYS}
    base = fresh() if fresh_start or not old else {k: old.get(k) for k in SERVER_KEYS}
    base = {**fresh(), **{k: v for k, v in base.items() if v is not None}}
    if base["status"] in ("complete", "accepted") and base.get("frozen") and content_hash(out) != base["frozen"]:
        base["stage_log"] = base["stage_log"] + [{"at": time.time(), "to": "draft", "action": "edited",
                                                  "note": f"changed after it was {base['status']}"}]
        base.update(status="draft", frozen="")
    return {**out, **base}


def apply(d, action, by, role, note=""):
    """The draft after an action. role: 'author' or 'reviewer' (a reviewer acting on their own draft is both).
    Raises ValueError when the action doesn't fit the draft's state or the person."""
    if action not in ACTIONS:
        raise ValueError(f"Unknown step: {action}")
    frm, to, who = ACTIONS[action]
    st = status_of(d)
    if st not in frm:
        raise ValueError(f"Can't {action.replace('_', ' ')} a draft that is {LABEL.get(st, st).lower()}")
    if who == "reviewer" and "reviewer" not in role:
        raise ValueError("Only the reviewer can do that")
    if who == "author" and "author" not in role:
        raise ValueError("Only the author can do that")
    if action == "send_back" and not note.strip():
        raise ValueError("Say what to change, so the author knows")
    if action == "complete" and not (d.get("refs") or (d.get("idea") or "").strip()):
        raise ValueError("There is nothing in this draft to mark complete")
    if action == "complete" and d.get("pmode", "shot") in ("shot", "scenes"):
        cards = [c for c in ((d.get("storyboard") or {}).get("cards") or []) if isinstance(c, dict) and c.get("image")]
        need = len((d.get("film") or {}).get("clips") or []) if d.get("pmode") == "scenes" else 1
        if len(cards) < max(need, 1):
            raise ValueError(f"Make the storyboard first: {len(cards)} of {max(need, 1)} still{'s' if need > 1 else ''} made")
    out = {**fresh(), **{k: v for k, v in d.items() if v is not None}}
    if action == "complete":
        out["frozen"] = content_hash(d)
    elif to == "draft":
        out["frozen"] = ""
    if action == "reopen" and st == "published":
        out["version"] = int(out.get("version") or 1) + 1
    out["stage_log"] = list(out.get("stage_log") or []) + [{"at": time.time(), "to": to, "action": action, "by": by,
                                                            "note": note.strip()}]
    out["status"] = to
    out["updated"] = time.time()
    return out


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:40] or "untitled"


def published_record(d, author, by):
    """The published version: the draft's content frozen, who made and accepted it, where it came from."""
    accepted = next((e for e in reversed(d.get("stage_log") or []) if e.get("action") == "accept"), {})
    title = (d.get("name") or "").strip() or (d.get("idea") or "").strip()[:40] or "Untitled"
    v = int(d.get("version") or 1)
    return {"id": f"{slug(title)}-{slug(author)}-v{v}", "title": title, "author": author, "version": v,
            "status": "published", "published_at": time.time(), "published_by": by,
            "accepted_by": accepted.get("by", ""), "from": d.get("from"), "storyboard": d.get("storyboard"),
            "pmode": d.get("pmode", "shot"),
            "draft": {k: v2 for k, v2 in d.items() if k not in SERVER_KEYS + ("updated", "from")}}
