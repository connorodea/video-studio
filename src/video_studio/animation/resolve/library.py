"""Read the editing-asset library (library.json, written by `au assets scan`) and choose by tag.

Kept independent of assets.py so this package works whether or not that module is installed: it
only needs the JSON file. Nothing here ever returns a fixed path; callers give tags and get an entry.
Entries with rights == "unlicensed" are never returned.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from ..env import get as env_get

DEFAULT_ROOTS = ["/Volumes/ToshibaODEA/AnimationUnlimited-assets", "/mnt/au-storage/assets"]
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
TEMPLATE_EXT = {".drfx", ".setting", ".comp"}  # Resolve/Fusion-native packs
CATEGORIES = ("lut", "transition", "overlay", "music", "title")


def root() -> Path:
    if env_get("AU_ASSETS"):
        return Path(env_get("AU_ASSETS"))
    return next((Path(r) for r in DEFAULT_ROOTS if Path(r).is_dir()), Path(DEFAULT_ROOTS[0]))


def load(base: Path | None = None) -> dict:
    base = Path(base or root())
    p = base / "library.json"
    if not p.exists():
        return {"root": str(base), "items": []}
    lib = json.loads(p.read_text())
    lib.setdefault("root", str(base))
    return lib


def category_of(e: dict) -> str:
    """The Resolve view of an entry: Fusion/Resolve templates count as titles."""
    if e["ext"] in TEMPLATE_EXT:
        return "title"
    return e["category"]


def usable(e: dict) -> bool:
    return e.get("rights") != "unlicensed" and bool(e.get("paths"))


def path_of(e: dict, lib: dict) -> Path:
    return Path(lib["root"]) / e["paths"][0]


def pool(lib: dict, category: str) -> list[dict]:
    items = [e for e in lib.get("items", []) if category_of(e) == category and usable(e)]
    if category in ("transition", "overlay"):  # these are composited as clips
        items = [e for e in items if e["ext"] in VIDEO_EXT]
    return items


def vocabulary(lib: dict) -> dict[str, dict[str, int]]:
    """{category: {tag: how many usable entries carry it}} - what the director may ask for."""
    out = {}
    for c in CATEGORIES:
        n = Counter(t for e in pool(lib, c) for t in e.get("tags", []))
        out[c] = dict(sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))[:40])
    return out


def pick(lib: dict, category: str, tags=(), seed: str = "") -> dict | None:
    """Entry matching the most tags (stable tie-break on `seed`); None if no tag matches or the pool is empty."""
    want = {t.lower() for t in tags}
    items = pool(lib, category)
    if want:
        scored = [(len(want & set(e.get("tags", []))), e) for e in items]
        best = max((s for s, _ in scored), default=0)
        if best == 0:
            return None
        items = [e for s, e in scored if s == best]
    if not items:
        return None
    return min(items, key=lambda e: hashlib.sha256((seed + e["id"]).encode()).hexdigest())


def describe(e: dict | None, lib: dict) -> dict | None:
    if not e:
        return None
    return {
        "id": e["id"],
        "name": e["name"],
        "path": str(path_of(e, lib)),
        "tags": e.get("tags", []),
        "duration": e.get("duration"),
    }
