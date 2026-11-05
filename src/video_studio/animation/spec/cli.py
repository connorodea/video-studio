"""`au spec ...`: author, check, render and export production specs."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import convert, export_fcpxml, export_otio, pipeline, schema, templates, timing
from .models import Production
from .templates import SpecError


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "video"


def parse_vars(items: list[str] | None) -> dict:
    out = {}
    for it in items or []:
        k, sep, v = it.partition("=")
        if not sep or not k:
            raise SpecError(f"--var needs name=value, got '{it}'")
        out[k.strip()] = v
    return out


def load(a) -> Production:
    return templates.load(a.file, parse_vars(a.var))


def cmd_new(a) -> int:
    v = parse_vars(a.var)
    src = templates.find(a.template)
    decl = templates.declared(templates.chain(src))
    doc = templates.resolve(
        src, {k: x for k, x in v.items() if k in decl or k != "topic"}
    )  # `topic` needs no declaration
    topic = v.get("topic")
    proj = doc.setdefault("project", {})
    if topic:
        proj.setdefault("topic", topic)
    proj.setdefault("title", a.title or topic or "Untitled")
    doc.setdefault("beats", [])
    templates.validate(doc, partial=True)
    doc = {"$schema": "https://github.com/connorodea/AnimationUnlimited/schemas/production.schema.json", **doc}
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if a.o:
        Path(a.o).write_text(text)
        print(f"wrote {a.o}: add beats (or run `au make`) then `au spec validate {a.o}`")
    else:
        sys.stdout.write(text)
    return 0


def cmd_validate(a) -> int:
    if a.partial:
        templates.validate(
            templates.resolve(Path(a.file) if Path(a.file).is_file() else a.file, parse_vars(a.var)), True
        )
        print(f"ok (partial): {a.file}")
        return 0
    spec = load(a)
    segs = timing.segments(spec)
    print(
        f"ok: {spec.project.title!r}, {len(spec.beats)} beats, ~{timing.total(segs) / 60:.1f} min (estimated), "
        f"{', '.join(f'{t.aspect} {t.width}x{t.height}' for t in spec.render.targets)}"
    )
    return 0


def cmd_render(a) -> int:
    spec = load(a)
    work = Path(a.out) / slug(spec.project.title)
    looks = {"lut": a.lut, "overlay": a.overlay, "skip": a.no_finish}
    pipeline.render(spec, work, a.backend, a.tts, a.music, looks, a.finisher, a.max_images, not a.no_generate)
    return 0


def work_for(a, spec: Production) -> Path | None:
    w = Path(a.work) if a.work else Path(a.out) / slug(spec.project.title)
    return w if w.is_dir() else None


def cmd_export(a) -> int:
    if not (a.otio or a.fcpxml):
        raise SpecError("choose --otio and/or --fcpxml")
    spec = load(a)
    work, stem = work_for(a, spec), Path(a.file).with_suffix("")
    for flag, mod, ext in ((a.otio, export_otio, ".otio"), (a.fcpxml, export_fcpxml, ".fcpxml")):
        if flag:
            out = mod.export(spec, Path(flag if isinstance(flag, str) else f"{stem}{ext}"), work, a.music)
            note = (
                "measured voice timings" if work and (work / "audio").is_dir() else "estimated timings (no render yet)"
            )
            print(f"wrote {out} ({note})")
    return 0


def cmd_schema(a) -> int:
    if a.write:
        print(f"wrote {schema.write()}")
    else:
        sys.stdout.write(schema.render())
    return 0


def cmd_migrate(a) -> int:
    from .. import formats

    sb = json.loads(Path(a.storyboard).read_text())
    spec = convert.storyboard_to_spec(
        sb, formats.load(a.format) if a.format else None, source=f"migrated from {Path(a.storyboard).name}"
    )
    text = spec.model_dump_json(indent=2, by_alias=True, exclude_none=True) + "\n"
    if a.o:
        Path(a.o).write_text(text)
        print(f"wrote {a.o}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_resolve(a) -> int:
    from . import resolve_import

    spec = load(a)
    kind = export_fcpxml if a.fcpxml else export_otio
    path = kind.export(spec, Path(a.file).with_suffix(".fcpxml" if a.fcpxml else ".otio"), work_for(a, spec), a.music)
    resolve_import.import_timeline(path, spec.project.title)
    print(f"imported {path.name} into Resolve as '{spec.project.title}'")
    return 0


def cmd_templates(a) -> int:
    for n in templates.names():
        doc = templates.read(templates.find(n))
        print(f"{n}\t{(doc.get('template') or {}).get('description', '')}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="au spec", description="The production spec: JSON master, XML export only.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def file_args(q, var=True):
        q.add_argument("file", help="episode spec (.json; may `extends` a template)")
        if var:
            q.add_argument("--var", action="append", metavar="NAME=VALUE", help="template variable (repeatable)")

    n = sub.add_parser("new", help="start a spec from a template")
    n.add_argument("--template", required=True, help="template name or path (au spec templates)")
    n.add_argument("--var", action="append", metavar="NAME=VALUE")
    n.add_argument("--title")
    n.add_argument("-o", help="write here instead of stdout")
    v = sub.add_parser("validate", help="check a spec against the schema")
    file_args(v)
    v.add_argument("--partial", action="store_true", help="a template or unfinished spec: check each section only")
    r = sub.add_parser("render", help="run the pipeline from a spec")
    file_args(r)
    r.add_argument("--backend", choices=["opentoonz", "preview", "remote"])
    r.add_argument("--tts", choices=["auto", "openai", "studio", "say"])
    r.add_argument("--music")
    r.add_argument("--lut")
    r.add_argument("--overlay")
    r.add_argument("--no-finish", action="store_true")
    r.add_argument("--finisher", choices=["ffmpeg", "resolve"])
    r.add_argument("--max-images", type=int, help="hard cap on images to generate (cost guard)")
    r.add_argument("--no-generate", action="store_true", help="do not generate missing images")
    r.add_argument("--out", default="out")
    e = sub.add_parser("export", help="write the timeline as OTIO and/or FCPXML 1.10")
    file_args(e)
    e.add_argument("--otio", nargs="?", const=True, metavar="PATH")
    e.add_argument("--fcpxml", nargs="?", const=True, metavar="PATH")
    e.add_argument("--work", help="folder of a finished render (measured voice timings, real card images)")
    e.add_argument("--music", help="music file to place on the music track")
    e.add_argument("--out", default="out")
    s = sub.add_parser("schema", help="print (or --write) the JSON Schema")
    s.add_argument("--write", action="store_true", help="rewrite schemas/production.schema.json")
    m = sub.add_parser("migrate", help="turn an old storyboard.json into a spec")
    m.add_argument("storyboard")
    m.add_argument("--format", help="format of the storyboard (default: the one it names, else short_reflection)")
    m.add_argument("-o")
    i = sub.add_parser("resolve", help="import the spec's timeline into a running DaVinci Resolve Studio")
    file_args(i)
    i.add_argument("--fcpxml", action="store_true", help="import FCPXML instead of OTIO")
    i.add_argument("--work")
    i.add_argument("--music")
    i.add_argument("--out", default="out")
    sub.add_parser("templates", help="list the templates")
    return p


def main(argv: list[str]) -> int:
    a = parser().parse_args(argv)
    try:
        return {
            "new": cmd_new,
            "validate": cmd_validate,
            "render": cmd_render,
            "export": cmd_export,
            "schema": cmd_schema,
            "migrate": cmd_migrate,
            "resolve": cmd_resolve,
            "templates": cmd_templates,
        }[a.cmd](a)
    except (SpecError, RuntimeError, ValueError, OSError) as e:
        print(f"au spec: {e}", file=sys.stderr)
        return 1
