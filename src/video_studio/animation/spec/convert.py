"""Moves between the three shapes of one video:

  format dict      what the pipeline reads today (`fmt`), unchanged
  spec document    the JSON production spec (models.py); templates are partial spec documents
  storyboard dict  what the director wrote and `au render` reads (`storyboard.json`)

`format_from_doc` / `doc_from_format` are plain dict mappings, so a preset survives the round trip
exactly. `storyboard_to_spec` is also the migration for storyboards written before the spec existed.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from pathlib import Path

from .. import cards
from .. import formats as formats_mod
from ..env import get as env_get
from .models import SPEC_VERSION, Production

FORMAT_KEYS = (
    "name",
    "description",
    "structure",
    "target_minutes",
    "words_per_minute",
    "seconds_per_image",
    "director_prompt",
    "tag_guidance",
    "topic_style",
    "topic_examples",
)
ASSET_KEYS = ("lut", "overlay", "overlay_opacity", "overlay_mode", "transition", "transition_opacity")
AUDIO_VOICE = ("sentence_pause_s", "target_lufs", "true_peak", "lra")


def _pick(src: dict, keys) -> dict:
    return {k: copy.deepcopy(src[k]) for k in keys if k in src}


def doc_from_format(fmt: dict) -> dict:
    """A format preset as a (partial) spec document: everything but the title and the beats."""
    audio = fmt.get("audio") or {}
    assets = fmt.get("assets") or {}
    doc: dict = {
        "spec_version": SPEC_VERSION,
        "format": {**_pick(fmt, FORMAT_KEYS), "chapter_plan": copy.deepcopy(fmt.get("chapters"))},
        "style": {
            "bible": fmt.get("style_bible", ""),
            "motions": list(fmt["motions"]),
            "transition_seconds": fmt.get("transition_seconds", 0.8),
        },
        "voice": {
            "voice": fmt.get("tts_voice", "sage"),
            "instructions": fmt.get("tts_instructions", ""),
            **_pick(audio, AUDIO_VOICE),
        },
        "music": {
            "mood": list(assets.get("music") or []),
            "level_db": audio.get("bed_db", -17),
            "ducking": copy.deepcopy(audio.get("duck")),
            "fade_out_s": audio.get("bed_fade_out_s", 9),
        },
        "assets": _pick(assets, ASSET_KEYS),
        "intro_card": copy.deepcopy(fmt.get("intro_card") or {"enabled": False}),
        "captions": copy.deepcopy(fmt.get("captions") or {"enabled": False}),
        "particles": copy.deepcopy(fmt.get("particles")),
        "project": {"thumbnail": copy.deepcopy(fmt.get("thumbnail") or {})},
    }
    return doc


def format_from_doc(doc: dict) -> dict:
    """The pipeline's `fmt` dict from a spec document (partial or whole). Inverse of `doc_from_format`."""
    f, st, vo, mu = (doc.get(k) or {} for k in ("format", "style", "voice", "music"))
    fmt = _pick(f, FORMAT_KEYS)
    fmt["chapters"] = copy.deepcopy(f.get("chapter_plan"))
    fmt.update(
        style_bible=st.get("bible", ""),
        motions=list(st.get("motions", [])),
        transition_seconds=st.get("transition_seconds", 0.8),
    )
    audio = _pick(vo, AUDIO_VOICE)
    audio.update(bed_db=mu.get("level_db", -17), bed_fade_out_s=mu.get("fade_out_s", 9))
    if mu.get("ducking") is not None:
        audio["duck"] = copy.deepcopy(mu["ducking"])
    fmt.update(tts_voice=vo.get("voice", "sage"), tts_instructions=vo.get("instructions", ""), audio=audio)
    assets = _pick(doc.get("assets") or {}, ASSET_KEYS)
    assets["music"] = list(mu.get("mood") or [])
    fmt["assets"] = {k: v for k, v in assets.items() if not (k == "transition_opacity" and v is None)}
    intro = copy.deepcopy(doc.get("intro_card") or {"enabled": False})
    intro.pop("quote", None)
    fmt.update(
        intro_card=intro,
        captions=copy.deepcopy(doc.get("captions") or {"enabled": False}),
        particles=copy.deepcopy(doc.get("particles")),
    )
    thumb = copy.deepcopy((doc.get("project") or {}).get("thumbnail") or {})
    thumb.pop("text", None)
    fmt["thumbnail"] = thumb
    return fmt


# --- spec -> pipeline ----------------------------------------------------------------------------
def spec_to_pipeline(spec: Production) -> tuple[dict, dict]:
    """(fmt, storyboard) for `cli.produce`. Beat images must exist as files by now (see `render.fill_images`)."""
    doc = spec.model_dump(mode="json")
    fmt = format_from_doc(doc)
    sb: dict = {
        "title": spec.project.title,
        "description": spec.project.description,
        "tags": list(spec.project.tags),
        "thumbnail_text": spec.project.thumbnail.text or spec.project.title,
        "format": spec.format.name,
        "beats": [],
    }
    for i, b in enumerate(spec.beats, 1):
        row = {
            "narration": b.narration,
            "image": b.image.path or b.image.name or b.id or f"beat_{i:03}",
            "motion": b.camera,
        }
        if b.layers:
            row["recipe"] = b.layers
        if b.chapter is not None:
            row["chapter"] = b.chapter
        if b.seconds != "auto":
            row["hold"] = b.seconds
        sb["beats"].append(row)
    if spec.chapters:
        sb["chapters"] = [c.title for c in spec.chapters]
    if spec.intro_card.quote:
        sb["quote"] = spec.intro_card.quote.model_dump(exclude_none=True)
    sb["key_art"] = spec.key_art.path if spec.key_art and spec.key_art.path else sb["beats"][0]["image"]
    if spec.provenance.image_generation:
        sb["image_generation"] = dict(spec.provenance.image_generation)
    if spec.edit:
        sb["edit"] = spec.edit
    return fmt, sb


# --- storyboard -> spec (also the migration of old storyboards) ----------------------------------
def models_used() -> list[dict]:
    """The models this machine would use right now, from the same settings the pipeline reads."""
    from .. import images, openrouter, providers

    out = []
    prov = providers.provider()
    director = env_get("AU_DIRECTOR_MODEL") or (
        providers.OPENAI_DIRECTOR_MODEL if prov == "openai" else openrouter.DIRECTOR_MODEL
    )
    out.append({"role": "director", "provider": prov, "model": director})
    ip = images.selected()
    model = {"replicate": images.REPLICATE_MODEL, "runware": images.RUNWARE_MODEL, "fal": "fal-ai/flux/schnell"}.get(
        ip
    ) or providers.image_model()
    out.append({"role": "image", "provider": ip, "model": model})
    out.append({"role": "voice", "provider": "openai", "model": env_get("AU_TTS_MODEL", "gpt-4o-mini-tts")})
    return out


def storyboard_to_spec(
    sb: dict,
    fmt: dict | None = None,
    topic: str | None = None,
    *,
    models: list[dict] | None = None,
    source: str | None = None,
) -> Production:
    """A validated spec from a storyboard dict. Storyboards written before the spec existed load here too."""
    fmt = copy.deepcopy(fmt) if fmt else formats_mod.load(sb.get("format") or formats_mod.DEFAULT)
    doc = doc_from_format(fmt)
    beats, titles = sb.get("beats") or [], list(sb.get("chapters") or [])
    used = [b.get("motion") or "still" for b in beats]
    doc["style"]["motions"] = list(dict.fromkeys([*doc["style"]["motions"], *used]))
    if titles and doc["format"].get("chapter_plan"):
        doc["format"]["chapter_plan"]["count"] = len(titles)
    elif not titles:
        doc["format"]["structure"], doc["format"]["chapter_plan"] = "single", None
    proj = doc["project"]
    proj.update(title=sb["title"], description=sb.get("description", ""), tags=list(sb.get("tags") or []))
    if topic:
        proj["topic"] = topic
    proj["thumbnail"]["text"] = sb.get("thumbnail_text")
    doc["chapters"] = [{"title": t} for t in titles]
    quote = sb.get("quote")
    if quote and cards.valid_quote(quote) and doc["intro_card"].get("enabled"):
        doc["intro_card"]["quote"] = {k: quote[k] for k in ("text", "author", "source") if quote.get(k)}
    doc["beats"] = []
    for i, b in enumerate(beats, 1):
        row = {
            "id": f"beat_{i:03}",
            "narration": b["narration"],
            "camera": b.get("motion") or "still",
            "image": {"path": b["image"], "name": Path(b["image"]).stem},
        }
        if b.get("recipe"):
            row["layers"] = b["recipe"]
        if titles:
            row["chapter"] = b.get("chapter", 0)
        if isinstance(b.get("hold"), (int, float)) and b["hold"] > 0:
            row["seconds"] = b["hold"]
        doc["beats"].append(row)
    if sb.get("key_art"):
        doc["key_art"] = {"path": sb["key_art"], "name": "key_art"}
    if sb.get("edit"):
        doc["edit"] = sb["edit"]
    doc["provenance"] = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": source or "storyboard",
        "models": models or [],
        "image_generation": dict(sb.get("image_generation") or {}),
    }
    return Production.model_validate(doc)
