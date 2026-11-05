"""The editing-asset library: LUTs, overlays, transitions, music and the rest, deduplicated by SHA-256.

  au assets scan [ROOT]            # walk ROOT (default: the library root), write library.json
  au assets list [--category C] [--tag T] [--rights R]
  au assets show <id-prefix | name>

The library root is $AU_ASSETS, else /Volumes/ToshibaODEA/AnimationUnlimited-assets, else
/mnt/au-storage/assets (the render host). Files live under ROOT; library.json sits beside them and
holds one entry per distinct file content, so the same grain overlay copied into four folders is one entry.
Rendering picks from it by tag (`pick`), never by a fixed path, and never picks rights == "unlicensed".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from .env import get as env_get

DEFAULT_ROOTS = ["/Volumes/ToshibaODEA/AnimationUnlimited-assets", "/mnt/au-storage/assets"]
SKIP_NAMES = {".DS_Store"}
SKIP_PARTS = ("proxy", "webshare")  # credentials, never indexed
LUT_EXT = {".cube", ".3dl", ".look"}
FONT_EXT = {".ttf", ".otf"}
AUDIO_EXT = {".mp3", ".wav", ".aif", ".aiff", ".m4a", ".flac"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
PROJECT_EXT = {".wfp", ".prproj", ".aep", ".drfx", ".mogrt", ".prfpset", ".ffx", ".setting"}
ALPHA_PIX = ("rgba", "bgra", "argb", "abgr", "yuva", "gbrap", "ya8", "ya16", "pal8")
UNLICENSED_FOLDERS = ("spotify_songsforvideoediting",)
OWN_ORIGINALS = ("connor o'dea",)  # his own songs in the covers folder are his to use
STOP = {
    "the",
    "and",
    "of",
    "a",
    "raw",
    "dev",
    "odea",
    "vidmation",
    "video",
    "automation",
    "film",
    "fusion",
    "mp4",
    "mov",
    "png",
    "jpg",
    "copy",
    "final",
    "motion",
    "templates",
    "template",
}
SYNONYMS = {
    "monochrome": "bw",
    "cinematic": "cinematic",
    "pastel": "pastel",
    "vintage": "vintage",
    "retro": "vintage",
    "grain": "grain",
    "grainy": "grain",
    "dirt": "dust",
    "dust": "dust",
    "scratch": "scratches",
    "scratches": "scratches",
    "damaged": "damaged",
    "leak": "light-leak",
    "leaks": "light-leak",
    "burn": "film-burn",
    "vhs": "vhs",
    "8mm": "8mm",
    "16mm": "16mm",
    "meditations": "meditation",
    "meditation": "meditation",
    "ambient": "ambient",
    "bokeh": "bokeh",
    "whoosh": "whoosh",
    "riser": "riser",
}


def root() -> Path:
    if env_get("AU_ASSETS"):
        return Path(env_get("AU_ASSETS"))
    for r in DEFAULT_ROOTS:
        if Path(r).is_dir():
            return Path(r)
    return Path(DEFAULT_ROOTS[0])


def index_path(base: Path | None = None) -> Path:
    return (base or root()) / "library.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(path: Path) -> dict:
    """duration, size and frame rate by ffprobe; alpha from the pixel format (and, for PNG, the alpha values)."""
    out = {"duration": None, "width": None, "height": None, "fps": None, "has_alpha": False, "codec": None}
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return out
    try:
        j = json.loads(r.stdout)
    except ValueError:
        return out
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v:
        out.update(width=v.get("width"), height=v.get("height"), codec=v.get("codec_name"))
        num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
        if float(den or 1) and float(num) > 0:
            out["fps"] = round(float(num) / float(den or 1), 3)
        out["has_alpha"] = any(str(v.get("pix_fmt", "")).startswith(p) for p in ALPHA_PIX)
    elif a:
        out["codec"] = a.get("codec_name")
    try:
        d = float(j.get("format", {}).get("duration"))
        out["duration"] = round(d, 3) if (a or (v and path.suffix.lower() not in IMAGE_EXT)) else None
    except (TypeError, ValueError):
        pass
    if out["has_alpha"] and path.suffix.lower() in IMAGE_EXT:  # an RGBA PNG whose alpha is all 255 is opaque
        try:
            from PIL import Image

            with Image.open(path) as im:
                lo, _ = im.convert("RGBA").getchannel("A").getextrema()
            out["has_alpha"] = lo < 255
        except Exception:
            pass
    return out


def tokens(rel: str) -> list[str]:
    words = re.findall(r"[a-z0-9&]+", rel.lower())
    return [w for w in words if w not in STOP and len(w) > 1]


def classify(rel: str, ext: str, info: dict) -> str:
    low = rel.lower()
    dur = info["duration"]
    if ext in LUT_EXT:
        return "lut"
    if ext in FONT_EXT:
        return "font"
    if ext in PROJECT_EXT:
        return "project_template"
    if ext in AUDIO_EXT:
        if "voiceover" in low:
            return "voiceover"
        return "music" if (dur or 0) >= 30 else "sfx"
    if ext in VIDEO_EXT:
        if "transition" in low or "tran+sfx" in low:
            return "transition"
        if re.search(r"overlay|grain|dust|leak|dirt|scratch|vhs|bokeh|particle|film matte|8mm|16mm", low):
            return "overlay" if "output-vid" not in low else "footage"
        if "title" in low:
            return "title_template"
        return "footage"
    if ext in IMAGE_EXT:
        if re.search(r"overlay|matte|\bframe\b|grain|dust|leak", low):
            return "overlay"
        if "title" in low:
            return "title_template"
        if re.search(r"\blut|color grade|cinematic tones|pastel", low):
            return "lut_preview"
        return "image"
    return "other"


def rights_for(rel: str, cat: str) -> str:
    """Music covers and streaming songs, and trial/demo fonts, are `unlicensed`: indexed, never auto-selected."""
    low = rel.lower()
    if cat == "font":  # trial / demo / personal-use builds forbid commercial video work
        return "unlicensed" if re.search(r"trial|personaluse|personal.use|[-_ ]demo", low) else "own"
    if cat != "music":
        return "own"
    if any(f in low for f in UNLICENSED_FOLDERS):
        return "unlicensed"
    if "music - audio recordings" in low:
        return "own" if any(o in low for o in OWN_ORIGINALS) else "unlicensed"
    return "own"


def tags_for(rel: str, cat: str, info: dict) -> list[str]:
    t = {SYNONYMS.get(w, w) for w in tokens(Path(rel).with_suffix("").as_posix())}
    t = {w for w in t if not re.fullmatch(r"\d+", w)}
    low = rel.lower()
    if re.search(r"film.?burn", low):
        t.add("film-burn")
    if re.search(r"light.?leak", low):
        t.add("light-leak")
    if "black & white" in low or "b&w" in low:
        t.add("bw")
    if cat == "music" and ("background_music" in low or "bg_music" in low):
        t.add("bed")
        if (info["duration"] or 0) >= 1800:
            t.add("ambient")
    if cat == "overlay" and "grain" in low:
        t.add("grain")
    if cat == "transition" and info["duration"]:
        t.add("short" if info["duration"] <= 0.8 else "long")
    return sorted(t)


def walk(base: Path):
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.name in SKIP_NAMES or p.name == "library.json" or p.name.startswith("._"):
            continue
        if any(s in p.name.lower() for s in SKIP_PARTS):
            continue
        yield p


def scan(base: Path | None = None, log=print) -> dict:
    """Index every file under `base`; identical contents share one entry. A rescan reuses unchanged files' hashes."""
    base = Path(base or root())
    prev = {}
    if index_path(base).exists():
        for e in json.loads(index_path(base).read_text()).get("items", []):
            for rel, sig in e.get("_seen", {}).items():
                prev[rel] = (sig, e)
    items: dict[str, dict] = {}
    n = 0
    for p in walk(base):
        rel = p.relative_to(base).as_posix()
        st = p.stat()
        sig = f"{st.st_size}:{int(st.st_mtime)}"
        if rel in prev and prev[rel][0] == sig:
            digest, old = prev[rel][1]["id"], prev[rel][1]
        else:
            digest, old = sha256(p), None
        e = items.get(digest)
        if e is None:
            if old is not None:
                e = {k: old[k] for k in old if k not in ("paths", "_seen")}
            else:
                info = (
                    probe(p)
                    if p.suffix.lower() in VIDEO_EXT | AUDIO_EXT | IMAGE_EXT
                    else {
                        "duration": None,
                        "width": None,
                        "height": None,
                        "fps": None,
                        "has_alpha": False,
                        "codec": None,
                    }
                )
                cat = classify(rel, p.suffix.lower(), info)
                e = {
                    "id": digest,
                    "name": p.name,
                    "ext": p.suffix.lower(),
                    "category": cat,
                    "tags": tags_for(rel, cat, info),
                    "duration": info["duration"],
                    "width": info["width"],
                    "height": info["height"],
                    "fps": info["fps"],
                    "has_alpha": info["has_alpha"],
                    "size": st.st_size,
                    "rights": rights_for(rel, cat),
                }
            e["paths"], e["_seen"] = [], {}
            items[digest] = e
        e["paths"].append(rel)
        e["_seen"][rel] = sig
        n += 1
        if n % 500 == 0:
            log(f"  {n} files, {len(items)} distinct")
    out = sorted(items.values(), key=lambda e: (e["category"], e["name"].lower(), e["id"]))
    for e in out:
        e["paths"].sort(key=lambda r: (len(r), r))
    lib = {"version": 1, "root": str(base), "files": n, "distinct": len(out), "items": out}
    index_path(base).write_text(json.dumps(lib, indent=1))
    return lib


def load(base: Path | None = None) -> dict:
    p = index_path(base)
    if not p.exists():
        return {"version": 1, "root": str(base or root()), "files": 0, "distinct": 0, "items": []}
    return json.loads(p.read_text())


def path_of(e: dict, base: Path | None = None) -> Path:
    return Path(base or root()) / e["paths"][0]


def usable(e: dict) -> bool:
    return e.get("rights") != "unlicensed"


def pick(category: str, tags=(), *, seed: str = "", lib: dict | None = None, kind: str | None = None) -> dict | None:
    """The best `category` entry for `tags`: most tags matched, ties broken by a stable hash of `seed`.
    Unlicensed entries are never returned. `kind` narrows to "video" or "image" for overlays and transitions."""
    lib = lib or load()
    want = {t.lower() for t in tags}
    pool = [e for e in lib["items"] if e["category"] == category and usable(e)]
    if kind == "video":
        pool = [e for e in pool if e["ext"] in VIDEO_EXT]
    elif kind == "image":
        pool = [e for e in pool if e["ext"] in IMAGE_EXT]
    if want:
        scored = [(len(want & set(e["tags"])), e) for e in pool]
        best = max((s for s, _ in scored), default=0)
        if best == 0:
            return None
        pool = [e for s, e in scored if s == best]
    if not pool:
        return None
    return min(pool, key=lambda e: hashlib.sha256((seed + e["id"]).encode()).hexdigest())


def find(query: str, lib: dict | None = None) -> dict | None:
    """An entry by id prefix or by (case-insensitive) name substring."""
    lib = lib or load()
    q = query.lower()
    for e in lib["items"]:
        if e["id"].startswith(q):
            return e
    return next((e for e in lib["items"] if q in e["name"].lower()), None)


def counts(lib: dict) -> dict:
    out: dict[str, dict] = {}
    for e in lib["items"]:
        c = out.setdefault(e["category"], {"distinct": 0, "files": 0})
        c["distinct"] += 1
        c["files"] += len(e["paths"])
    return out


def _row(e: dict) -> str:
    d = f"{e['duration']:.1f}s" if e["duration"] else "-"
    res = f"{e['width']}x{e['height']}" if e["width"] else "-"
    return f"{e['id'][:10]}  {e['category']:<16} {e['rights']:<10} {d:>8} {res:>10}  {e['name']}  [{','.join(e['tags'][:6])}]"


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="au assets", description="the deduplicated editing-asset library")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="index a folder (default: the library root) into library.json")
    s.add_argument("root", nargs="?")
    li = sub.add_parser("list", help="list entries")
    li.add_argument("--category")
    li.add_argument("--tag", action="append", default=[])
    li.add_argument("--rights")
    sh = sub.add_parser("show", help="one entry in full, by id prefix or name")
    sh.add_argument("query")
    a = p.parse_args(argv)
    base = Path(a.root) if getattr(a, "root", None) else None
    if a.cmd == "scan":
        lib = scan(base)
        print(f"{lib['files']} files -> {lib['distinct']} distinct, written to {index_path(base)}")
        for c, n in sorted(counts(lib).items()):
            print(f"  {c:<18} {n['distinct']:>5} distinct  ({n['files']} files)")
        return 0
    lib = load()
    if a.cmd == "list":
        rows = [
            e
            for e in lib["items"]
            if (not a.category or e["category"] == a.category)
            and all(t in e["tags"] for t in a.tag)
            and (not a.rights or e["rights"] == a.rights)
        ]
        print("\n".join(_row(e) for e in rows) or "no matches")
        print(f"{len(rows)} entries", file=sys.stderr)
        return 0
    e = find(a.query, lib)
    if not e:
        print(f"au assets: nothing matches '{a.query}'", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in e.items() if k != "_seen"}, indent=2))
    return 0
