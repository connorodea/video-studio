"""The EDITING_PACK folder: count it, and install its Resolve-native parts where Resolve looks for them.

  au resolve inventory PACK            # counts and sizes by type, as Markdown on stdout
  au resolve install PACK [--dry-run]  # copy LUTs and Fusion/Resolve templates into Resolve's user folders
  au resolve uninstall                 # remove exactly the files the install put there

Installing only ever COPIES, never overwrites a file that differs and never touches anything it did not
create; the manifest records every file so `uninstall` can undo it. Credential-looking files are skipped.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections import defaultdict
from pathlib import Path

SUPPORT = Path.home() / "Library/Application Support/Blackmagic Design/DaVinci Resolve"
LUT_DIR = SUPPORT / "LUT" / "AnimationUnlimited"
TEMPLATES = SUPPORT / "Fusion" / "Templates"
MANIFEST = SUPPORT / "AnimationUnlimited-install.json"
SKIP = ("proxy", "webshare", "password", "credential", ".env", "quicklotz", "quickbidz", "buylotz")
LUT_EXT = {".cube", ".3dl"}
VIDEO = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
AUDIO = {".mp3", ".wav", ".aif", ".aiff", ".m4a", ".flac"}
TITLE_EXT = {".setting", ".drfx", ".comp", ".mogrt", ".prproj", ".wfp", ".aep", ".ffx", ".prfpset"}
ORDER = (
    "LUTs",
    "Transitions",
    "Overlays",
    "Titles / templates",
    "SFX",
    "Music",
    "Fonts",
    "Resolve .drfx",
    "Fusion .setting / .comp",
    "PowerGrades (.drx)",
    "Other",
)


def skipped(p: Path) -> bool:
    low = p.as_posix().lower()
    return any(s in low for s in SKIP) or p.name.startswith(("._", ".DS_Store"))


def kind_of(rel: str) -> list[str]:
    """Types a file counts toward; a .drfx counts as both 'Resolve .drfx' and 'Titles / templates'."""
    p = Path(rel)
    ext, low = p.suffix.lower(), rel.lower()
    out = []
    if ext in LUT_EXT:
        out.append("LUTs")
    if ext == ".drx" or "powergrade" in low:
        out.append("PowerGrades (.drx)")
    if ext == ".drfx":
        out.append("Resolve .drfx")
    if ext in (".setting", ".comp"):
        out.append("Fusion .setting / .comp")
    if ext in TITLE_EXT or (
        ext in VIDEO | {".png"} and ("title" in low or "lower third" in low or "lowerthird" in low)
    ):
        out.append("Titles / templates")
    if ext in (".ttf", ".otf"):
        out.append("Fonts")
    if ext in VIDEO:
        if "transition" in low:
            out.append("Transitions")
        elif any(w in low for w in ("overlay", "grain", "dust", "leak", "burn", "scratch")):
            out.append("Overlays")
    if ext in AUDIO:
        out.append("SFX" if any(w in low for w in ("sfx", "sound", "whoosh", "riser")) else "Music")
    return out or ["Other"]


def inventory(root: Path) -> dict[str, dict]:
    rows = defaultdict(lambda: {"files": 0, "bytes": 0})
    for p in sorted(root.rglob("*")):
        if not p.is_file() or skipped(p.relative_to(root)):
            continue
        for k in kind_of(p.relative_to(root).as_posix()):
            rows[k]["files"] += 1
            rows[k]["bytes"] += p.stat().st_size
    return {k: rows[k] for k in ORDER if k in rows}


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def markdown(root: Path, extra: list[str] | None = None) -> str:
    inv = inventory(root)
    lines = ["# EDITING_PACK inventory", "", f"Root: `{root}`", "", "| Type | Files | Size |", "|---|---:|---:|"]
    lines += [f"| {k} | {v['files']} | {human(v['bytes'])} |" for k, v in inv.items()]
    total = sum(v["bytes"] for k, v in inv.items() if k != "Resolve .drfx")
    lines += ["", "A file can count under more than one type (a `.drfx` is both a Resolve pack and a template).", ""]
    return "\n".join(lines + (extra or [])) + "\n"


# --- install --------------------------------------------------------------------
def destination(rel: str) -> Path | None:
    p, low = Path(rel), rel.lower()
    ext = p.suffix.lower()
    if ext in LUT_EXT:
        return LUT_DIR / p.name
    if ext == ".drfx":
        return TEMPLATES / p.name
    if ext in (".setting", ".comp"):
        sub = (
            "Transitions"
            if "transition" in low
            else "Generators"
            if "generator" in low or "background" in low
            else "Effects"
            if "effect" in low
            else "Titles"
        )
        return TEMPLATES / "Edit" / sub / "AnimationUnlimited" / p.name
    return None


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def install(root: Path, dry_run: bool = False, manifest: Path | None = None, log=print) -> dict:
    manifest = manifest or MANIFEST
    done = json.loads(manifest.read_text()) if manifest.exists() else {"files": {}}
    res = {"copied": 0, "same": 0, "conflict": [], "planned": []}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if not p.is_file() or skipped(rel) or (dest := destination(rel.as_posix())) is None:
            continue
        if dest.exists():
            if sha(dest) == sha(p):
                res["same"] += 1
            else:  # a different file by this name: keep both, never overwrite
                dest = dest.with_name(f"{dest.stem}-{sha(p)[:8]}{dest.suffix}")
                if dest.exists():
                    res["same"] += 1
                    continue
                res["conflict"].append(str(dest))
        res["planned"].append(str(dest))
        if dry_run:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
        done["files"][str(dest)] = sha(dest)
        res["copied"] += 1
    if not dry_run and res["copied"]:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(done, indent=1))
    log(
        f"install: {res['copied']} copied, {res['same']} already there, {len(res['planned'])} planned"
        f"{' (dry run)' if dry_run else ''}"
    )
    return res


def uninstall(manifest: Path | None = None, log=print) -> int:
    """Remove the files `install` copied, only if they are still byte-identical to what was installed."""
    manifest = manifest or MANIFEST
    if not manifest.exists():
        log("uninstall: nothing recorded")
        return 0
    done = json.loads(manifest.read_text())
    gone, kept = 0, []
    for f, digest in done["files"].items():
        p = Path(f)
        if p.exists() and sha(p) == digest:
            p.unlink()
            gone += 1
        elif p.exists():
            kept.append(f)  # edited since: leave it
    manifest.write_text(json.dumps({"files": {f: done["files"][f] for f in kept}}, indent=1))
    log(f"uninstall: removed {gone}, left {len(kept)} edited files")
    return gone
