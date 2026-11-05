"""`au finish WORK --with resolve|ffmpeg` and `au resolve status`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .. import formats
from . import connector, finisher, pack


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="au", description="finish a produced folder, or check DaVinci Resolve")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser(
        "finish", help="re-finish a folder (silent.mp4 + voice.wav + storyboard.json) without re-animating"
    )
    f.add_argument("work")
    f.add_argument("--with", dest="engine", choices=["resolve", "ffmpeg"], default="ffmpeg")
    f.add_argument("--format", help="preset name or path (default: the storyboard's own format)")
    f.add_argument("--music", help="music bed file (default: the plan_edit/format pick from the library)")
    r = sub.add_parser("resolve", help="DaVinci Resolve checks and the editing pack")
    r.add_argument("what", choices=["status", "inventory", "install", "uninstall"])
    r.add_argument("pack", nargs="?", help="EDITING_PACK folder (inventory, install)")
    r.add_argument("--dry-run", action="store_true", help="install: list what would be copied")
    r.add_argument("--write", help="inventory: also write the Markdown to this file")
    a = p.parse_args(argv)
    try:
        if a.cmd == "resolve" and a.what in ("inventory", "install"):
            if not a.pack:
                raise RuntimeError(f"{a.what} needs the pack folder")
            if a.what == "inventory":
                md = pack.markdown(Path(a.pack))
                print(md)
                if a.write:
                    Path(a.write).write_text(md)
            else:
                pack.install(Path(a.pack), a.dry_run)
            return 0
        if a.cmd == "resolve" and a.what == "uninstall":
            pack.uninstall()
            return 0
        if a.cmd == "resolve":
            ok, line = connector.status()
            print(("ready: " if ok else "not ready: ") + line)
            return 0 if ok else 1
        work = Path(a.work)
        name = a.format or json.loads((work / "storyboard.json").read_text()).get("format", formats.DEFAULT)
        final = finisher.finish_work(work, formats.load(name), a.music, use_resolve=a.engine == "resolve")
        print(f"done: {final}")
    except Exception as e:
        print(f"au: {e}")
        return 1
    return 0
