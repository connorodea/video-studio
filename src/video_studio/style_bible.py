"""Per-tenant, versioned Style Bible documents stored in the `presets` table (kind="style_bible").

A style bible defines the repeatable production grammar for a channel or film series: format, visual look,
character design, on-screen text constraints, pacing and shot lengths, camera movement, procedural sound rules,
closing title card, and game-feel HUD overlays.

Each edit increments `version` and preserves a bounded snapshot of prior revisions inside `config["revisions"]`.
At most one style bible per tenant is marked `active=True`; the director pipeline and film workflow automatically
load and obey the active bible when planning and rendering.
"""

from __future__ import annotations

import copy
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from video_studio.db import Preset, utcnow
from video_studio.film_styles import get_style, normalize_style_id

MAX_REVISIONS = 50
DEFAULT_SFX_CUES = ["whoosh", "pop", "hit", "typewriter", "ui_click", "riser"]


class FormatRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    width: int = Field(default=1920, ge=320, le=3840)
    height: int = Field(default=1080, ge=320, le=2160)
    fps: int = Field(default=30, ge=12, le=60)
    min_duration_s: int = Field(default=120, ge=5, le=1200)
    max_duration_s: int = Field(default=180, ge=5, le=1200)
    letterbox_px: int = Field(default=44, ge=0, le=240)
    voiceover: bool = False
    code_drawn_only: bool = True


class LookRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    background: str = Field(
        default="Deep dark stage with a thin muted floor line and clean negative space.",
        max_length=400,
    )
    palette: list[str] = Field(
        default_factory=lambda: ["#0d1017", "#1a2030", "#4ea8de", "#ff4d6d", "#f8f9fa"],
        max_length=12,
    )
    lighting: str = Field(
        default=(
            "Diegetic practical light sources only (lamps, screens, streetlights, moonlight) with soft radial glows."
        ),
        max_length=400,
    )
    camera_perspective: str = Field(default="side-on 2D stage view", max_length=160)
    line_style: str = Field(default="simple flat shapes with subtle wobbly grey outlines", max_length=240)
    avoid: list[str] = Field(default_factory=lambda: ["stock footage", "photorealistic clutter"], max_length=30)


class CharacterRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protagonist: str = Field(
        default=(
            "Minimalist round-headed figure in a signature colour, dot eyes, expressive single-line brows, "
            "simple limbs."
        ),
        max_length=500,
    )
    secondary: str = Field(
        default=(
            "Taller pure-black silhouette with a glowing accent outline and narrow slit eyes "
            "representing inner tension."
        ),
        max_length=500,
    )
    primary_color: str = Field(default="#4ea8de", max_length=32)
    accent_color: str = Field(default="#ff4d6d", max_length=32)
    expression_focus: str = Field(default="eyebrows and posture carry emotional shifts", max_length=240)


class TextRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    font: str = Field(default="Comic Neue", max_length=80)
    narrator_max_words: int = Field(default=8, ge=1, le=25)
    narrator_position: Literal["top_center", "bottom_center", "center"] = "top_center"
    narrator_color: str = Field(default="#ffffff", max_length=32)
    dialogue_color: str = Field(default="#ff4d6d", max_length=32)
    transition: Literal["fade", "cut", "typewriter"] = "fade"


class PacingRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calm_shot_min_s: float = Field(default=4.0, ge=0.5, le=30.0)
    calm_shot_max_s: float = Field(default=8.0, ge=0.5, le=60.0)
    montage_shot_s: float = Field(default=1.0, ge=0.2, le=10.0)
    continuous_motion: bool = True
    squash_and_stretch: bool = True


class CameraRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_framing: str = Field(default="locked static frame", max_length=160)
    emotional_move: str = Field(default="slow push-in on emotional beats", max_length=160)
    object_cuts: str = Field(default="hard cut to tight close-ups of key props", max_length=160)


class SoundRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    procedural_sfx_only: bool = True
    youtube_safe: bool = True
    cues: list[str] = Field(default_factory=lambda: list(DEFAULT_SFX_CUES), max_length=20)


class TitleCardRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration_s: float = Field(default=12.0, ge=1.0, le=30.0)
    reveal: Literal["typewriter", "fade", "pop"] = "typewriter"
    underline_style: str = Field(default="wavy accent underline", max_length=120)
    closing_lines: int = Field(default=2, ge=0, le=4)
    end_fade: Literal["black", "white", "none"] = "black"


class GameFeelRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hud_counter: str = Field(default="DAY", max_length=40)
    pop_counters: bool = True
    persistent_prop_unlock: bool = True
    impact_flash_and_speed_lines: bool = True
    parallax_scroll: bool = True


class StyleBibleRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    updated_at: str
    spec: dict[str, Any]


class StyleBibleConfig(BaseModel):
    """Full structured configuration stored inside Preset.config when kind == 'style_bible'."""

    model_config = ConfigDict(extra="forbid")
    version: int = Field(default=1, ge=1)
    active: bool = False
    style_id: str | None = None
    format: FormatRules = Field(default_factory=FormatRules)
    look: LookRules = Field(default_factory=LookRules)
    character_design: CharacterRules = Field(default_factory=CharacterRules)
    text_rules: TextRules = Field(default_factory=TextRules)
    pacing: PacingRules = Field(default_factory=PacingRules)
    camera_rules: CameraRules = Field(default_factory=CameraRules)
    sound_rules: SoundRules = Field(default_factory=SoundRules)
    title_card: TitleCardRules = Field(default_factory=TitleCardRules)
    game_feel: GameFeelRules = Field(default_factory=GameFeelRules)
    notes: str = Field(default="", max_length=4000)
    revisions: list[StyleBibleRevision] = Field(default_factory=list)

    @field_validator("style_id")
    @classmethod
    def _valid_style_id(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_style_id(value)


RULE_SECTIONS = (
    "style_id",
    "format",
    "look",
    "character_design",
    "text_rules",
    "pacing",
    "camera_rules",
    "sound_rules",
    "title_card",
    "game_feel",
    "notes",
)


def seed_for_style(style_id: str, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Adapt a style bible config around a chosen animation style from the catalog."""
    style = get_style(style_id)
    data = copy.deepcopy(base or {})
    data["style_id"] = style.id
    look = dict(data.get("look") or {})
    look["palette"] = list(style.palette)
    look["background"] = f"{style.name} stage: {style.description}"
    if style.render_hints.get("lighting"):
        look["lighting"] = f"{style.render_hints['lighting']} lighting tuned for {style.name}"
    data["look"] = look
    char = dict(data.get("character_design") or {})
    char["primary_color"] = style.palette[2]
    char["accent_color"] = style.palette[3]
    data["character_design"] = char
    text = dict(data.get("text_rules") or {})
    text["dialogue_color"] = style.palette[3]
    text["narrator_color"] = style.palette[4]
    data["text_rules"] = text
    return data


def snapshot_spec(config: dict[str, Any]) -> dict[str, Any]:
    """Extract the rule fields (excluding version/active/revisions) for version history."""
    return {k: copy.deepcopy(config[k]) for k in RULE_SECTIONS if k in config}


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def normalize_bible_config(raw: dict[str, Any]) -> dict[str, Any]:
    return StyleBibleConfig.model_validate(raw).model_dump(mode="json")


def serialize_bible(row: Preset, version: int | None = None) -> dict[str, Any]:
    cfg = normalize_bible_config(row.config or {})
    active_version = cfg["version"]
    if version is not None and version != active_version:
        match = next((r for r in cfg.get("revisions", []) if r["version"] == version), None)
        if match is None:
            raise KeyError(f"style bible version {version} not found")
        resolved = {**cfg, **match["spec"], "version": version}
    else:
        resolved = cfg
    return {
        "id": str(row.id),
        "name": row.name,
        "kind": row.kind,
        "version": resolved["version"],
        "latest_version": active_version,
        "active": bool(cfg.get("active", False)),
        "style_id": resolved.get("style_id"),
        "config": resolved,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def find_bible(db: Session, tenant_id: uuid.UUID, ref: str) -> Preset | None:
    """Lookup a tenant's style bible by UUID or exact name."""
    try:
        uid = uuid.UUID(ref)
    except ValueError:
        uid = None
    if uid is not None:
        row = db.execute(
            select(Preset).where(Preset.id == uid, Preset.tenant_id == tenant_id, Preset.kind == "style_bible")
        ).scalar_one_or_none()
        if row is not None:
            return row
    return db.execute(
        select(Preset).where(Preset.name == ref, Preset.tenant_id == tenant_id, Preset.kind == "style_bible")
    ).scalar_one_or_none()


def list_bibles(db: Session, tenant_id: uuid.UUID) -> list[Preset]:
    return list(
        db.execute(
            select(Preset)
            .where(Preset.tenant_id == tenant_id, Preset.kind == "style_bible")
            .order_by(Preset.updated_at.desc(), Preset.created_at.desc())
        ).scalars()
    )


def active_bible_row(db: Session, tenant_id: uuid.UUID) -> Preset | None:
    for row in list_bibles(db, tenant_id):
        if isinstance(row.config, dict) and row.config.get("active") is True:
            return row
    return None


def load_active_bible(db: Session, tenant_id: uuid.UUID) -> dict[str, Any] | None:
    row = active_bible_row(db, tenant_id)
    return serialize_bible(row) if row is not None else None


def activate_bible(db: Session, tenant_id: uuid.UUID, target: Preset) -> Preset:
    """Mark `target` active and clear `active` on every other style bible owned by this tenant."""
    now = utcnow()
    for row in list_bibles(db, tenant_id):
        cfg = normalize_bible_config(row.config or {})
        want = row.id == target.id
        if cfg.get("active") != want:
            cfg["active"] = want
            row.config = cfg
            row.updated_at = now
    db.commit()
    db.refresh(target)
    return target


def bump_bible_config(
    current: dict[str, Any],
    patch: dict[str, Any],
    *,
    replace: bool = False,
    rewrite_for_style: str | None = None,
) -> dict[str, Any]:
    """Produce the next versioned StyleBibleConfig dict, appending the previous spec to `revisions`."""
    prev = normalize_bible_config(current)
    history = list(prev.get("revisions", []))
    history.append(
        {
            "version": prev["version"],
            "updated_at": utcnow().isoformat(),
            "spec": snapshot_spec(prev),
        }
    )
    history = history[-MAX_REVISIONS:]

    clean_patch = {k: v for k, v in patch.items() if k not in ("version", "active", "revisions")}
    if replace:
        candidate: dict[str, Any] = {
            **clean_patch,
            "version": prev["version"] + 1,
            "active": prev["active"],
            "revisions": history,
        }
    else:
        base_spec = snapshot_spec(prev)
        merged = deep_merge(base_spec, clean_patch)
        candidate = {
            **merged,
            "version": prev["version"] + 1,
            "active": prev["active"],
            "revisions": history,
        }

    if rewrite_for_style:
        adapted = seed_for_style(rewrite_for_style, candidate)
        adapted["version"] = prev["version"] + 1
        adapted["active"] = prev["active"]
        adapted["revisions"] = history
        candidate = adapted

    return normalize_bible_config(candidate)


def director_prompt_block(bible: dict[str, Any] | None) -> str:
    """Compact rule block injected into director planning and shot stages when an active bible exists."""
    if not bible:
        return ""
    cfg = bible.get("config") if isinstance(bible.get("config"), dict) else bible
    parsed = StyleBibleConfig.model_validate(cfg)
    name = bible.get("name", "Active Style Bible")
    lines = [
        f"ACTIVE STYLE BIBLE ({name}, v{parsed.version}"
        + (f", style={parsed.style_id}" if parsed.style_id else "")
        + "):",
        f"- Format: {parsed.format.width}x{parsed.format.height} @ {parsed.format.fps}fps, "
        f"voiceover={'on' if parsed.format.voiceover else 'off (text-on-screen only)'}, "
        f"letterbox={parsed.format.letterbox_px}px.",
        f"- Look: {parsed.look.background} Lighting: {parsed.look.lighting} "
        f"Perspective: {parsed.look.camera_perspective}. Lines: {parsed.look.line_style}. "
        f"Palette: {', '.join(parsed.look.palette)}.",
        f"- Characters: {parsed.character_design.protagonist} Secondary: {parsed.character_design.secondary}",
        f"- Text rules: font={parsed.text_rules.font}, max {parsed.text_rules.narrator_max_words} words per "
        f"narrator line ({parsed.text_rules.narrator_position}, {parsed.text_rules.transition}).",
        f"- Pacing: calm shots {parsed.pacing.calm_shot_min_s}-{parsed.pacing.calm_shot_max_s}s, "
        f"montage shots ~{parsed.pacing.montage_shot_s}s, continuous motion={parsed.pacing.continuous_motion}.",
        f"- Camera: default={parsed.camera_rules.default_framing}; emotional={parsed.camera_rules.emotional_move}; "
        f"objects={parsed.camera_rules.object_cuts}.",
        f"- Sound: procedural_sfx_only={parsed.sound_rules.procedural_sfx_only}, "
        f"cues={', '.join(parsed.sound_rules.cues)}.",
        f"- Title card: final {parsed.title_card.duration_s}s ({parsed.title_card.reveal}, "
        f"{parsed.title_card.underline_style}, fade to {parsed.title_card.end_fade}).",
        f"- Game feel: hud={parsed.game_feel.hud_counter}, pop_counters={parsed.game_feel.pop_counters}, "
        f"impact_flash={parsed.game_feel.impact_flash_and_speed_lines}, parallax={parsed.game_feel.parallax_scroll}.",
    ]
    if parsed.look.avoid:
        lines.append(f"- Avoid: {', '.join(parsed.look.avoid)}.")
    if parsed.notes:
        lines.append(f"- Extra direction: {parsed.notes}")
    return "\n".join(lines)
