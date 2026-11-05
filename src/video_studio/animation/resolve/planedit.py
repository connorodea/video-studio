"""`plan_edit`: the director's say in the Resolve edit, expressed as library TAGS, never file paths.

The director calls the tool once; `check` rejects unknown styles/tags with a message it can act on, and the
accepted request is stored in the storyboard (`sb["edit"]`). `resolve` turns tags into concrete assets
at finish time, so the same storyboard works on any machine whose library carries those tags.
"""

from __future__ import annotations

from . import library
from .edl import BLEND_MODES, TRANSITION_STYLES

EDIT_STEP = """
EDIT PLAN (DaVinci Resolve)
This video is finished in DaVinci Resolve. Before submit_storyboard, call plan_edit ONCE to choose, by TAG from
the editing library, the colour look (LUT), the transition style between beats, the opening title template, an
optional film-texture overlay and the music mood. Match the choices to the topic's emotion (a grief essay wants a
muted, low-contrast look and few transitions; an upbeat list wants more contrast and a transition per chapter).
Use only tags the tool lists. If a category has no tags, leave it out."""


def available(lib: dict | None = None) -> bool:
    return any(library.pool(lib or library.load(), c) for c in library.CATEGORIES)


def tool(lib: dict | None = None) -> dict:
    lib = lib or library.load()
    vocab = library.vocabulary(lib)
    listing = "; ".join(f"{c}: {', '.join(t) or '(none)'}" for c, t in ((c, list(v)) for c, v in vocab.items()))
    tags = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "function",
        "function": {
            "name": "plan_edit",
            "description": "Choose the Resolve edit by library tag. Available tags - " + listing,
            "parameters": {
                "type": "object",
                "properties": {
                    "lut": {"type": "object", "properties": {"tags": tags}},
                    "transition": {
                        "type": "object",
                        "properties": {
                            "style": {
                                "type": "string",
                                "enum": list(TRANSITION_STYLES),
                                "description": "cut = plain cuts; overlay = a transition clip from the library over the cut",
                            },
                            "tags": tags,
                            "every": {"type": "string", "enum": ["chapter", "beat"]},
                            "opacity": {"type": "number"},
                        },
                    },
                    "title": {
                        "type": "object",
                        "properties": {"enabled": {"type": "boolean"}, "tags": tags, "seconds": {"type": "number"}},
                    },
                    "texture": {
                        "type": "object",
                        "properties": {
                            "tags": tags,
                            "opacity": {"type": "number"},
                            "mode": {"type": "string", "enum": list(BLEND_MODES)},
                        },
                    },
                    "music": {"type": "object", "properties": {"tags": tags}},
                    "codec": {"type": "string", "enum": ["h264", "h265"]},
                    "reason": {"type": "string", "description": "One sentence: why this look fits the topic."},
                },
                "required": ["reason"],
            },
        },
    }


def check(args: dict, lib: dict | None = None) -> list[str]:
    """Problems the director must fix; empty means accepted."""
    lib = lib or library.load()
    vocab = library.vocabulary(lib)
    p = []
    for key, cat in (
        ("lut", "lut"),
        ("transition", "transition"),
        ("title", "title"),
        ("texture", "overlay"),
        ("music", "music"),
    ):
        sec = args.get(key) or {}
        bad = [t for t in sec.get("tags", []) if t.lower() not in vocab[cat]]
        if bad:
            p.append(f"{key}: unknown tags {bad}; available: {list(vocab[cat])[:25] or 'none in the library'}")
    tr = args.get("transition") or {}
    if tr.get("style", "cut") not in TRANSITION_STYLES:
        p.append(f"transition.style must be one of {TRANSITION_STYLES}")
    if tr.get("style") == "overlay" and not tr.get("tags") and not vocab["transition"]:
        p.append("transition.style overlay needs transition clips in the library; use cut")
    for key in ("opacity",):
        for sec in (args.get("transition") or {}, args.get("texture") or {}):
            if key in sec and not 0 < float(sec[key]) <= 1:
                p.append(f"{key} must be in (0, 1]")
    return p


def default(fmt: dict) -> dict:
    """What to ask for when the director did not call plan_edit: the format's own `assets` tags."""
    a = fmt.get("assets") or {}
    return {
        "lut": {"tags": a.get("lut") or []},
        "transition": {
            "style": "overlay" if a.get("transition") else "cut",
            "tags": a.get("transition") or [],
            "opacity": a.get("transition_opacity", 0.6),
            "every": "chapter",
        },
        "texture": {
            "tags": a.get("overlay") or [],
            "opacity": a.get("overlay_opacity", 0.12),
            "mode": a.get("overlay_mode", "screen"),
        },
        "music": {"tags": a.get("music") or []},
        "reason": "format defaults",
    }


def resolve(request: dict, lib: dict, seed: str = "") -> dict:
    """Tags -> assets. Returns the plan edl.build() takes, plus `decisions` (what was asked and what matched)."""
    got, notes = {}, []

    def one(cat: str, tags) -> dict | None:
        if not tags:
            return None
        e = library.pick(lib, cat, tags, seed)
        if e is None:
            notes.append(f"no usable {cat} matches {list(tags)}; skipped")
        return e

    lut = one("lut", (request.get("lut") or {}).get("tags"))
    got["look"] = {"path": str(library.path_of(lut, lib)), "id": lut["id"], "tags": lut["tags"]} if lut else None

    tr = request.get("transition") or {}
    clips = []
    if tr.get("style") == "overlay":
        tags = set(t.lower() for t in tr.get("tags", []))
        for e in sorted(library.pool(lib, "transition"), key=lambda e: (e["name"], e["id"])):
            if not tags or tags & set(e.get("tags", [])):
                clips.append(library.describe(e, lib))
        if not clips:
            notes.append(f"no transition clips match {sorted(tags)}; plain cuts")
    got["transition"] = {
        "style": "overlay" if clips else "cut",
        "clips": clips,
        "every": tr.get("every", "chapter"),
        "opacity": float(tr.get("opacity", 0.6)),
        "mode": "screen",
    }

    tx = request.get("texture") or {}
    e = one("overlay", tx.get("tags"))
    got["texture"] = (
        {
            "path": str(library.path_of(e, lib)),
            "id": e["id"],
            "opacity": float(tx.get("opacity", 0.12)),
            "mode": tx.get("mode", "screen"),
        }
        if e
        else None
    )

    ti = request.get("title") or {}
    t = one("title", ti.get("tags")) if ti.get("enabled", True) else None
    got["title"] = {
        "enabled": ti.get("enabled", True),
        "seconds": float(ti.get("seconds", 4.0)),
        "path": str(library.path_of(t, lib)) if t else None,
        "id": t["id"] if t else None,
    }

    m = one("music", (request.get("music") or {}).get("tags"))
    got["music"] = str(library.path_of(m, lib)) if m else None
    got["render"] = {"codec": request.get("codec", "h264")}
    got["decisions"] = {
        "request": request,
        "notes": notes,
        "picked": {
            "lut": got["look"] and got["look"]["id"],
            "texture": e["id"] if e else None,
            "title": got["title"]["id"],
            "music": m["id"] if m else None,
            "transition_clips": len(clips),
        },
    }
    return got
