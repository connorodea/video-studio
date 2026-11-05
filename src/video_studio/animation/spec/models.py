"""The production spec: one JSON document that says everything about one video.

JSON + JSON Schema (2020-12) is the master format. `schemas/production.schema.json` is generated from
these models (`au spec schema`), and a test keeps the two in sync. XML (OpenTimelineIO, FCPXML) is
export-only: see export_otio.py and export_fcpxml.py.

`spec_version` is the contract. A change that old files cannot satisfy bumps it; `migrate.py` carries
older documents forward.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .. import cards
from .. import motion as mo
from ..animate import RECIPES
from ..particles import KINDS

SPEC_VERSION = "1.0"

Hex = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]
Motion = Literal[mo.MOTIONS]
Recipe = Literal[tuple(RECIPES)]
Pos = Annotated[float, Field(gt=0)]
NonNeg = Annotated[float, Field(ge=0)]


class M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- project -------------------------------------------------------------------------------------
class Thumbnail(M):
    text: str | None = Field(
        None, description="Thumbnail words, the most important one in CAPS. The director writes it."
    )
    words: int = Field(3, ge=1, le=8)
    background: Hex = "#ffffff"
    text_color: Hex = "#111111"
    accent_color: Hex = "#d4141c"


class Project(M):
    title: str = Field(min_length=1, max_length=100, description="YouTube title (under 70 characters is better).")
    description: str = ""
    tags: list[str] = []
    topic: str | None = Field(None, description="The request that produced this video.")
    language: str = "en"
    thumbnail: Thumbnail = Thumbnail()


# --- format reference ----------------------------------------------------------------------------
class ChapterPlan(M):
    """Chapter-format pacing and the look of the numbered chapter cards."""

    count: int = Field(ge=1)
    hook_words: int = Field(ge=0)
    chapter_words: int = Field(ge=1)
    conclusion_words: int = Field(ge=0)
    card_seconds: Pos
    fade_in_s: NonNeg
    fade_out_s: NonNeg
    background: Hex = "#000000"
    color: Hex = "#FFFFFF"


class FormatRef(M):
    name: str = Field(min_length=1, description="Name of the format the document was built from.")
    description: str = ""
    structure: Literal["single", "chapters"] = "single"
    target_minutes: Pos
    words_per_minute: Pos
    seconds_per_image: Pos
    chapter_plan: ChapterPlan | None = None
    director_prompt: str = Field("", description="The writing brief the director follows.")
    tag_guidance: str = ""
    topic_style: str = ""
    topic_examples: list[str] = []


# --- look and sound ------------------------------------------------------------------------------
class Style(M):
    bible: str = Field("", description="Image style bible, appended to every image prompt.")
    motions: list[Motion] = Field(min_length=1, description="Camera moves a beat may use.")
    transition_seconds: NonNeg = 0.8


class Voice(M):
    provider: Literal["auto", "openai", "studio", "say"] = "auto"  # say = studio (old name)
    voice: str = "sage"
    instructions: str = ""
    sentence_pause_s: NonNeg = 0.6
    target_lufs: float = Field(-16, le=0)
    true_peak: float = Field(-1.5, le=0)
    lra: Pos = 7


class Ducking(M):
    threshold: Pos = 0.02
    ratio: Pos = 2.5
    attack: Pos = 30
    release: Pos = 600


class Music(M):
    mood: list[str] = Field([], description="Library tags to pick a bed by (for example bed, ambient).")
    asset: str | None = Field(None, description="A file path or library id; wins over `mood`.")
    level_db: float = Field(-17, le=0, description="Bed level under the voice.")
    ducking: Ducking | None = Ducking()
    fade_out_s: NonNeg = 9


class Assets(M):
    """Editing-library picks, by tag. Concrete files are chosen at finish time."""

    lut: list[str] = []
    overlay: list[str] = []
    overlay_opacity: Annotated[float, Field(ge=0, le=1)] = 0.2
    overlay_mode: str = "screen"
    transition: list[str] | None = None
    transition_opacity: Annotated[float, Field(ge=0, le=1)] | None = None


class Captions(M):
    enabled: bool = True
    case: Literal["sentence", "upper"] = "sentence"
    font: Literal["sans", "serif"] = "sans"
    bold: bool = False
    size_pct: Pos = 5.0
    y_pct: Annotated[float, Field(ge=0, le=100)] = 55
    words_min: int = Field(3, ge=1)
    words_max: int = Field(9, ge=1)
    color: Hex = "#FFFFFF"
    shadow: bool = True
    fade_s: NonNeg = 0.2

    @model_validator(mode="after")
    def _range(self):
        if self.words_min > self.words_max:
            raise ValueError("words_min must not exceed words_max")
        return self


class Quote(M):
    text: str
    author: str
    source: str | None = None


class IntroCard(M):
    enabled: bool = True
    seconds: Pos = 10
    quote: Quote | None = Field(None, description="A REAL quote with its real author, or null. Never invented.")
    background: Hex = "#000000"
    font: Literal["sans", "serif"] = "serif"
    italic: bool = False
    color: Hex = "#FFFFFF"
    attribution_color: Hex = "#9a9a9a"

    @model_validator(mode="after")
    def _real_quote(self):
        if self.quote is not None and not cards.valid_quote(self.quote.model_dump()):
            raise ValueError("intro_card.quote needs real words (25 or fewer) and a named author; use null for no card")
        return self


class Particles(M):
    kind: Literal[KINDS]
    density: Pos = 5
    color: Hex = "#FFFFFF"
    coverage: Annotated[float, Field(ge=0, le=1)] = 1.0


# --- chapters and beats --------------------------------------------------------------------------
class ChapterRef(M):
    title: str = Field(min_length=1, description="A full sentence, no number in it.")
    concept: str = ""


class ImageSpec(M):
    prompt: str | None = Field(None, description="Image prompt (no text in the image). The style bible is added.")
    path: str | None = Field(None, description="An existing image file; wins over `prompt`.")
    name: str | None = Field(None, description="Name the director gave the image (beat_001, key_art).")
    reference: Literal["none", "key_art"] = Field("key_art", description="Reference policy for generation.")

    @model_validator(mode="after")
    def _has_source(self):
        if not (self.prompt or self.path):
            raise ValueError("an image needs a `prompt` or a `path`")
        return self


class Beat(M):
    id: str | None = None
    chapter: int | None = Field(None, ge=0, description="0 = hook, 1..N = chapters, N+1 = conclusion.")
    narration: str = Field(min_length=1)
    image: ImageSpec
    camera: Motion = "still"
    layers: Recipe | None = Field(None, description="Layer motion recipe for the layered animation.")
    seconds: Pos | Literal["auto"] = Field("auto", description='Hold time; "auto" = the length of the voice.')


# --- output --------------------------------------------------------------------------------------
class RenderTarget(M):
    name: str = "youtube-1080p"
    aspect: Literal["16:9", "9:16"] = "16:9"
    width: int = Field(1920, ge=16)
    height: int = Field(1080, ge=16)
    fps: Pos = 24
    codec: Literal["h264", "h265", "prores"] = "h264"

    @model_validator(mode="after")
    def _aspect(self):
        a, b = (int(x) for x in self.aspect.split(":"))
        if abs(self.width * b - self.height * a) > max(self.width, self.height) * 0.02:
            raise ValueError(f"{self.width}x{self.height} is not {self.aspect}")
        return self


class Render(M):
    targets: list[RenderTarget] = Field([RenderTarget()], min_length=1)
    backend: Literal["opentoonz", "preview", "remote"] = "opentoonz"


class ModelUse(M):
    role: Literal["director", "image", "voice", "layers", "other"]
    provider: str
    model: str
    version: str | None = None


class Provenance(M):
    generator: str = "animationunlimited"
    created_at: str | None = None
    source: str | None = Field(None, description="Where this document came from (for example a migrated storyboard).")
    models: list[ModelUse] = []
    image_generation: dict[str, int] = Field({}, description='Images per "provider/reference".')


# --- the document --------------------------------------------------------------------------------
class Production(M):
    schema_: str | None = Field(None, alias="$schema")
    spec_version: Literal["1.0"] = SPEC_VERSION
    project: Project
    format: FormatRef
    style: Style
    voice: Voice
    music: Music = Music()
    assets: Assets = Assets()
    intro_card: IntroCard = IntroCard(enabled=False)
    captions: Captions = Captions()
    particles: Particles | None = None
    chapters: list[ChapterRef] = []
    key_art: ImageSpec | None = None
    beats: list[Beat] = Field(min_length=1)
    render: Render = Render()
    finisher: Literal["ffmpeg", "resolve"] = "ffmpeg"
    edit: dict[str, Any] | None = Field(None, description="The director's Resolve plan_edit request, by library tag.")
    seed: int | None = Field(None, description="Seeds the library picks and particles so a rerun looks the same.")
    provenance: Provenance = Provenance()

    @model_validator(mode="after")
    def _consistent(self):
        problems: list[str] = []
        motions = set(self.style.motions)
        ids = [b.id for b in self.beats if b.id]
        if len(ids) != len(set(ids)):
            problems.append("beat ids must be unique")
        for i, b in enumerate(self.beats, 1):
            if b.camera not in motions:
                problems.append(f"beat {i}: camera '{b.camera}' is not in style.motions {sorted(motions)}")
        if self.format.structure == "chapters":
            plan = self.format.chapter_plan
            if plan is None:
                problems.append("format.structure is 'chapters' but format.chapter_plan is missing")
            elif len(self.chapters) != plan.count:
                problems.append(f"format.chapter_plan.count is {plan.count} but chapters has {len(self.chapters)}")
            top = len(self.chapters) + 1
            for i, b in enumerate(self.beats, 1):
                if b.chapter is None or not 0 <= b.chapter <= top:
                    problems.append(f"beat {i}: chapter must be 0..{top} in a chapter format")
        elif self.chapters or any(b.chapter is not None for b in self.beats):
            problems.append("chapters and beat.chapter are only for format.structure 'chapters'")
        if problems:
            raise ValueError("; ".join(problems))
        return self


class DirectorBeat(M):
    """What the director submits for one beat. Same names as the old storyboard, so both stay readable."""

    narration: str = Field(min_length=1)
    image: str = Field(description="Name of an image you generated (beat_001 ...).")
    motion: Motion
    recipe: Recipe | None = None
    seconds: Pos | None = Field(None, description="Only to force a hold time; omit to follow the voice.")


class DirectorSubmission(M):
    """The structured output of the director: the creative fields of the spec, as a JSON Schema."""

    title: str = Field(min_length=1, max_length=100)
    description: str = ""
    tags: list[str] = []
    thumbnail_text: str = Field(min_length=1)
    quote: Quote | None = Field(None, description="A REAL quote with its real author, or omit.")
    beats: list[DirectorBeat] | None = None
