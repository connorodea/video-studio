"""Run the existing pipeline from a spec: write storyboard.json, make the missing images, call `cli.produce`."""

from __future__ import annotations

import json
from pathlib import Path

from .. import cli, providers
from .. import images as flux
from .convert import spec_to_pipeline
from .models import Production
from .templates import SpecError

RENDERER = {"aspect": "16:9", "width": 1920, "height": 1080, "fps": 24}  # what render.py/opentoonz draw today


def unsupported_targets(spec: Production) -> list[str]:
    return [
        f"{t.name} ({t.width}x{t.height} @ {t.fps:g} fps)"
        for t in spec.render.targets
        if (t.width, t.height, float(t.fps)) != (RENDERER["width"], RENDERER["height"], RENDERER["fps"])
    ]


def fill_images(spec: Production, work: Path, max_images: int | None = None, log=print) -> Production:
    """Generate every image that has a prompt but no file yet. `max_images` is the hard cost cap."""
    (work / "images").mkdir(parents=True, exist_ok=True)
    spec = spec.model_copy(deep=True)
    todo = [spec.key_art] if spec.key_art else []
    todo += [b.image for b in spec.beats]
    todo = [i for i in todo if not (i.path and Path(i.path).expanduser().exists())]
    if max_images is not None and len(todo) > max_images:
        raise SpecError(f"{len(todo)} images are missing but --max-images is {max_images}")
    key = None
    for n, img in enumerate(todo, 1):
        if not img.prompt:
            raise SpecError(f"image {img.name or n} has a path that does not exist and no prompt: {img.path}")
        name = img.name or f"image_{n:03}"
        out = work / "images" / f"{name}.png"
        refs = [key] if key and img.reference == "key_art" and name != "key_art" else []
        if flux.selected() != "openai" and flux.reference_mode() == "none":
            refs = []  # FLUX gets no reference: the style bible carries the look
        prompt = img.prompt + (f"\nStyle: {spec.style.bible}" if spec.style.bible and not refs else "")
        providers.generate_image(prompt, out, refs)
        img.path = str(out)
        key = out if name == "key_art" else key
        log(f"   image {n}/{len(todo)}: {out.name}")
    return spec


def prepare(spec: Production, work: Path, max_images: int | None = None, generate: bool = True, log=print):
    """Write production.json + storyboard.json into `work`; returns (spec, fmt)."""
    work.mkdir(parents=True, exist_ok=True)
    if generate:
        spec = fill_images(spec, work, max_images, log)
    fmt, sb = spec_to_pipeline(spec)
    (work / "production.json").write_text(spec.model_dump_json(indent=2, by_alias=True, exclude_none=True))
    (work / "storyboard.json").write_text(json.dumps(sb, indent=2))
    return spec, fmt


def render(
    spec: Production,
    work: Path,
    backend: str | None = None,
    tts: str | None = None,
    music: str | None = None,
    looks: dict | None = None,
    finisher: str | None = None,
    max_images: int | None = None,
    generate: bool = True,
    log=print,
) -> Path:
    bad = unsupported_targets(spec)
    if bad:
        raise SpecError(
            f"the renderer draws 16:9 1920x1080 at 24 fps only; unsupported render targets: {', '.join(bad)}. "
            "`au spec export` still writes timelines for them."
        )
    spec, fmt = prepare(spec, work, max_images, generate, log)
    fin = finisher or spec.finisher
    return cli.produce(
        work,
        fmt,
        backend or spec.render.backend,
        tts or spec.voice.provider,
        music or spec.music.asset,
        looks or {},
        **({"finisher": fin} if fin != "ffmpeg" else {}),
    )
