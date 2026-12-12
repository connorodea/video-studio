"""Tenant-scoped film workflow state, scene contracts, and approval-gate transitions.

Each film lives under `<data_dir>/tenants/<tenant_id>/films/<film_id>/state.json` (atomic replace).
No cross-tenant lookup is possible because the path is strictly partitioned by tenant UUID and every film id
is validated as a UUID before touching the filesystem.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from video_studio.film_sfx import SFX_NAMES, normalize_sfx_name
from video_studio.film_styles import normalize_style_id
from video_studio.style_bible import StyleBibleConfig

FilmStatus = Literal[
    "planning",
    "awaiting_approval",
    "approved",
    "rendering",
    "rendered",
    "exported",
    "failed",
]

SceneKind = Literal["calm", "montage", "closeup", "title_card"]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class FilmIdea(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=1, le=20)
    title: str = Field(min_length=2, max_length=160)
    summary: str = Field(min_length=10, max_length=600)
    true_story: bool = False
    fact_check_required: bool = False
    fact_check_notes: str = Field(default="", max_length=400)


class FilmIdeasPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ideas: list[FilmIdea] = Field(min_length=1, max_length=20)


class FilmScene(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^sc\d{1,3}$")
    duration_s: float = Field(gt=0.2, le=60.0)
    kind: SceneKind = "calm"
    visual: str = Field(min_length=3, max_length=500)
    camera: str = Field(default="locked", max_length=120)
    narrator_text: str = Field(default="", max_length=240)
    dialogue_text: str = Field(default="", max_length=240)
    hud_day: int | None = Field(default=None, ge=0, le=9999)
    hud_pop: str = Field(default="", max_length=40)
    sfx: list[str] = Field(default_factory=list, max_length=8)
    impact_flash: bool = False
    has_shadow: bool = False
    prop_label: str = Field(default="", max_length=60)

    @field_validator("sfx")
    @classmethod
    def _clean_sfx(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            try:
                cue = normalize_sfx_name(item)
            except ValueError:
                continue
            if cue in SFX_NAMES and cue not in cleaned:
                cleaned.append(cue)
        return cleaned


class FilmScenePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=160)
    scenes: list[FilmScene] = Field(min_length=1, max_length=80)


class FilmThumbnailConcept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=1, le=3)
    text: str = Field(min_length=1, max_length=60)
    visual: str = Field(min_length=3, max_length=300)
    accent: str = Field(default="", max_length=32)

    @field_validator("text")
    @classmethod
    def _max_three_words(cls, value: str) -> str:
        words = value.strip().split()
        if not words:
            raise ValueError("thumbnail text cannot be empty")
        if len(words) > 3:
            words = words[:3]
        return " ".join(words)


class FilmThumbnailsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thumbnails: list[FilmThumbnailConcept] = Field(min_length=3, max_length=3)


class FilmTitlesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    titles: list[str] = Field(min_length=5, max_length=5)


class FilmState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    tenant_id: str
    idea: str
    title: str
    style_id: str = "flat_design"
    style_bible_id: str | None = None
    style_bible_version: int | None = None
    style_bible: dict[str, Any] = Field(default_factory=lambda: StyleBibleConfig().model_dump(mode="json"))
    status: FilmStatus = "planning"
    revision: int = Field(default=1, ge=1)
    scenes: list[FilmScene] = Field(default_factory=list)
    history: list[dict[str, Any]] = Field(default_factory=list)
    latest_render_job_id: str | None = None
    latest_export_job_id: str | None = None
    latest_plan_job_id: str | None = None
    frame_gate_id: str | None = None
    thumbnails: list[dict[str, Any]] = Field(default_factory=list)
    titles: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)
    updated_at: str = Field(default_factory=_now_iso)

    @field_validator("style_id")
    @classmethod
    def _valid_style(cls, value: str) -> str:
        return normalize_style_id(value)

    @property
    def total_duration_s(self) -> float:
        return round(sum(s.duration_s for s in self.scenes), 2)

    def spec_digest(self) -> str:
        """Deterministic hash of scenes + style + bible config, used to bind reference-frame approvals."""
        payload = {
            "style_id": self.style_id,
            "style_bible": self.style_bible,
            "scenes": [s.model_dump(mode="json") for s in self.scenes],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def enforce_text_rules(scenes: list[FilmScene], bible_config: dict[str, Any]) -> list[FilmScene]:
    """Clamp narrator text word count to the active style bible's text_rules.narrator_max_words."""
    cfg = StyleBibleConfig.model_validate(bible_config)
    max_words = cfg.text_rules.narrator_max_words
    fixed: list[FilmScene] = []
    for idx, scene in enumerate(scenes, start=1):
        words = scene.narrator_text.strip().split()
        trimmed = " ".join(words[:max_words]) if len(words) > max_words else scene.narrator_text.strip()
        fixed.append(scene.model_copy(update={"id": f"sc{idx}", "narrator_text": trimmed}))
    return fixed


def film_dir(data_dir: Path, tenant_id: uuid.UUID, film_id: uuid.UUID) -> Path:
    return data_dir / "tenants" / str(tenant_id) / "films" / str(film_id)


def film_state_path(data_dir: Path, tenant_id: uuid.UUID, film_id: uuid.UUID) -> Path:
    return film_dir(data_dir, tenant_id, film_id) / "state.json"


def save_film(data_dir: Path, tenant_id: uuid.UUID, state: FilmState) -> FilmState:
    fid = uuid.UUID(state.id)
    state.updated_at = _now_iso()
    path = film_state_path(data_dir, tenant_id, fid)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return state


def load_film(data_dir: Path, tenant_id: uuid.UUID, film_id: uuid.UUID) -> FilmState | None:
    path = film_state_path(data_dir, tenant_id, film_id)
    if not path.is_file():
        return None
    return FilmState.model_validate_json(path.read_text(encoding="utf-8"))


def list_films(data_dir: Path, tenant_id: uuid.UUID, limit: int = 50) -> list[FilmState]:
    root = data_dir / "tenants" / str(tenant_id) / "films"
    if not root.is_dir():
        return []
    items: list[FilmState] = []
    for child in root.iterdir():
        state_file = child / "state.json"
        if state_file.is_file():
            try:
                items.append(FilmState.model_validate_json(state_file.read_text(encoding="utf-8")))
            except ValueError:
                continue
    items.sort(key=lambda f: f.updated_at, reverse=True)
    return items[:limit]


def default_test_scenes(duration_s: float = 10.0, title: str = "FOCUS") -> list[FilmScene]:
    """Fixed 10-second multi-beat no-voiceover scene list used by style-test and offline integration tests."""
    scale = max(0.3, duration_s / 10.0)
    return [
        FilmScene(
            id="sc1",
            duration_s=round(3.0 * scale, 2),
            kind="calm",
            visual="Minimalist character stands under a warm streetlamp on a quiet dark stage.",
            camera="locked",
            narrator_text="Day one starts in silence.",
            hud_day=1,
            sfx=["whoosh"],
            has_shadow=True,
        ),
        FilmScene(
            id="sc2",
            duration_s=round(2.5 * scale, 2),
            kind="montage",
            visual="Character sprints forward while city skyline scrolls behind in parallax.",
            camera="parallax_scroll",
            narrator_text="Keep moving past doubt.",
            dialogue_text="Too slow.",
            hud_day=7,
            hud_pop="+10",
            sfx=["pop", "hit"],
            impact_flash=True,
            has_shadow=True,
            prop_label="lantern",
        ),
        FilmScene(
            id="sc3",
            duration_s=round(2.0 * scale, 2),
            kind="closeup",
            visual="Tight close-up on the glowing lantern resting on the floor line.",
            camera="hard_cut_closeup",
            narrator_text="Small sparks compound.",
            hud_day=30,
            hud_pop="30 DAYS",
            sfx=["ui_click", "riser"],
            prop_label="lantern",
        ),
        FilmScene(
            id="sc4",
            duration_s=round(2.5 * scale, 2),
            kind="title_card",
            visual=f"Closing title card revealing {title} letter by letter with wavy accent underline.",
            camera="slow_push_in",
            narrator_text=title,
            dialogue_text="Begin again.",
            sfx=["typewriter"],
        ),
    ]
