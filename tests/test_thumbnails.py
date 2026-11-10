"""Tests for UPS-684: 3 A/B thumbnail variants per video (1280x720 and 1080x1920)
from AI media providers (Replicate/fal) or strong video frames, with high-contrast
title text, files API exposure, and plain-word CLI output in `video-studio show`."""

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from video_studio import cli, tui
from video_studio.config import Settings
from video_studio.metadata import write_bundle
from video_studio.providers.base import MediaProvider, MediaResult, ProviderError
from video_studio.storage import DOWNLOADABLE, available_downloads
from video_studio.thumbnails import (
    FALLBACK_TEXT,
    FRAMINGS,
    LANDSCAPE_SIZE,
    MIN_TEXT_LUMINANCE,
    THUMBNAIL_FILES,
    VARIANT_COUNT,
    VERTICAL_SIZE,
    ai_thumbnail_provider,
    build_prompt,
    luminance,
    render_thumbnail,
    safe_box,
    score_frame,
    strong_frames,
    text_color,
    write_thumbnails,
)
from video_studio.timeline import Asset, CaptionStyle, Provenance, Timeline, VisualClip


def _prov() -> Provenance:
    return Provenance(source="test", license="generated")


def _sharp_scene_image(path: Path, base_rgb: tuple[int, int, int], accent_rgb: tuple[int, int, int]) -> Path:
    """Create a high-contrast, textured image with strong edges so frame scoring can rank it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (1280, 720), base_rgb)
    draw = ImageDraw.Draw(img)
    for x in range(0, 1280, 64):
        draw.rectangle([x, 80, x + 32, 640], fill=accent_rgb)
    for y in range(100, 620, 72):
        draw.line([(0, y), (1280, y)], fill=(255, 255, 255), width=4)
    img.save(path)
    return path


# --- luminance & high-contrast palette selection ----------------------------------------------------------------


def test_luminance_bounds_and_short_hex():
    assert luminance("#000000") == pytest.approx(0.0)
    assert luminance("#ffffff") == pytest.approx(1.0)
    assert luminance("#fff") == pytest.approx(1.0)
    assert luminance("000") == pytest.approx(0.0)
    assert luminance("not-a-hex") == 0.0
    assert luminance("#12") == 0.0


def test_text_color_falls_back_when_palette_is_all_dark():
    # Deep-ocean palette where every entry is too dark to read over a dark scrim.
    dark_palette = ["#091420", "#13293d", "#1d4260", "#0e2235"]
    assert all(luminance(c) < MIN_TEXT_LUMINANCE for c in dark_palette)
    chosen = text_color(dark_palette)
    assert chosen == FALLBACK_TEXT == "#f0ece4"
    assert luminance(chosen) >= MIN_TEXT_LUMINANCE


def test_text_color_keeps_bright_palette_entry():
    palette = ["#120e0b", "#1f1812", "#f5a623", "#2b2016"]
    chosen = text_color(palette)
    assert chosen == "#f5a623"
    assert luminance(chosen) >= MIN_TEXT_LUMINANCE


def test_text_color_handles_empty_or_none_palette():
    assert text_color([]) == FALLBACK_TEXT
    assert text_color(None) == FALLBACK_TEXT


# --- prompt building & framing variants -------------------------------------------------------------------------


def test_build_prompt_prefers_thumbnail_concept_and_forbids_text():
    script = {
        "title": "Why Flights Never Fly Straight",
        "thumbnail_concept": "High-altitude view of a glowing curved flight path over a dark ocean at dusk.",
        "scenes": [{"visual_notes": "An airport terminal at dawn."}],
    }
    channel = {
        "niche": "aviation explainers",
        "palette_hex": ["#0b132b", "#1c2541", "#f5a623"],
        "visual_style": "Clean geometric light trails over deep navy maps.",
    }
    prompt = build_prompt(script, channel)
    assert "glowing curved flight path" in prompt
    assert "airport terminal" not in prompt
    assert "aviation explainers" in prompt
    assert "#0b132b" in prompt
    assert "Clean geometric light trails" in prompt
    assert "Why Flights Never Fly Straight" not in prompt
    assert "no text" in prompt.lower()
    assert "left third" in prompt.lower()


def test_build_prompt_falls_back_to_visual_notes_or_title_and_truncates():
    script = {
        "title": "Hidden Tunnels",
        "scenes": [
            {"visual_notes": ""},
            {"visual_notes": "Lantern-lit brick archway receding into fog."},
        ],
    }
    prompt = build_prompt(script)
    assert "Lantern-lit brick archway" in prompt
    assert "no text" in prompt.lower()

    long_script = {"thumbnail_concept": "dramatic clouds " * 200}
    capped = build_prompt(long_script, max_chars=400)
    assert len(capped) <= 400
    assert "no text" in capped.lower()


def test_framings_are_distinct():
    assert len(FRAMINGS) == 9
    assert len(set(FRAMINGS)) == len(FRAMINGS)


# --- high-contrast rendering in 1280x720 and 1080x1920 ----------------------------------------------------------


@pytest.mark.parametrize("size", [LANDSCAPE_SIZE, VERTICAL_SIZE])
def test_render_thumbnail_upgrades_dark_text_to_high_contrast_in_both_sizes(tmp_path, size):
    width, height = size
    out = tmp_path / f"thumb_{width}x{height}.jpg"
    bg = Image.new("RGB", (800, 600), (18, 24, 38))
    # Pass an unreadably dark text_color (#101820); render_thumbnail must upgrade it to high-contrast light text.
    dark_style = CaptionStyle(font_size=80, text_color="#101820", stroke_color="#000000", box_color=None)
    info = render_thumbnail(
        bg,
        "How Submarine Cables Cross the Pacific",
        dark_style,
        width,
        height,
        out,
        variant=1,
    )
    with Image.open(out) as img:
        assert img.format == "JPEG"
        assert img.size == (width, height)
        x0, y0, x1, y1 = info["text_box"]
        safe = safe_box(width, height)
        assert safe[0] <= x0 and safe[1] <= y0 and x1 <= safe[2] and y1 <= safe[3]
        region = img.crop((x0, y0, x1, y1)).convert("RGB")
        assert any(r > 200 and g > 200 and b > 180 for r, g, b in region.get_flattened_data())
    assert luminance(info["text_color"]) >= MIN_TEXT_LUMINANCE


# --- strong frame scoring & selection ---------------------------------------------------------------------------


def test_strong_frames_ranks_sharp_high_contrast_scenes_over_dark_flat_frames(tmp_path):
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    # Scene 0 is a nearly black flat frame (weakest); Scenes 1..3 are sharp, high-contrast images.
    flat = media_dir / "v0.png"
    Image.new("RGB", (1280, 720), (8, 8, 10)).save(flat)
    s1 = _sharp_scene_image(media_dir / "v1.png", (20, 60, 140), (245, 180, 40))
    _sharp_scene_image(media_dir / "v2.png", (120, 25, 60), (60, 230, 200))
    _sharp_scene_image(media_dir / "v3.png", (25, 110, 70), (250, 220, 90))

    with Image.open(flat) as flat_im, Image.open(s1) as sharp_im:
        assert score_frame(sharp_im) > score_frame(flat_im) * 3

    tl = Timeline(
        duration_ms=8000,
        assets=[
            Asset(id=f"visual_0{i}", kind="image", path=f"media/v{i}.png", sha256="0" * 64, provenance=_prov())
            for i in range(4)
        ],
        items=[VisualClip(asset_id=f"visual_0{i}", start_ms=i * 2000, duration_ms=2000) for i in range(4)],
    )
    picked = strong_frames(tmp_path, tl, count=3)
    assert len(picked) == 3
    picked_ids = [label for _img, label in picked]
    assert "visual_00" not in picked_ids
    assert set(picked_ids) == {"visual_01", "visual_02", "visual_03"}


# --- AI MediaProvider integration & fallback --------------------------------------------------------------------


class FakeAIMediaProvider(MediaProvider):
    """Fake Replicate/fal MediaProvider that records queries and can fail on chosen indices."""

    def __init__(self, fail_indices: set[int] | None = None):
        self.calls: list[tuple[str, int, int, int]] = []
        self.fail_indices = fail_indices or set()

    def fetch(self, query: str, index: int, out_dir: Path, width: int, height: int) -> MediaResult:
        self.calls.append((query, index, width, height))
        if index in self.fail_indices:
            raise ProviderError(f"simulated provider error on variant {index}", retryable=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / f"ai_thumb_{index}.png"
        palette = [(40, 110, 200), (190, 60, 90), (30, 150, 110)][index % 3]
        _sharp_scene_image(dest, palette, (240, 210, 80))
        return MediaResult(
            path=dest,
            kind="image",
            provenance=Provenance(
                source="replicate:black-forest-labs/flux-schnell",
                license="replicate-commercial",
                query=query,
            ),
        )


def test_ai_thumbnail_provider_uses_existing_replicate_or_fal_key_only():
    # Off when media_provider is procedural/stock or no existing key is configured.
    assert ai_thumbnail_provider(Settings(media_provider="procedural", replicate_api_token="r8_x")) is None
    assert ai_thumbnail_provider(Settings(media_provider="replicate", replicate_api_token="", fal_api_key="")) is None
    # Uses Replicate when replicate_api_token is set, or fal when fal_api_key is set.
    rep = ai_thumbnail_provider(Settings(media_provider="replicate", replicate_api_token="r8_test"))
    assert rep is not None and rep.__class__.__name__ == "ReplicateImageProvider"
    fal = ai_thumbnail_provider(Settings(media_provider="fal", replicate_api_token="", fal_api_key="fal_test"))
    assert fal is not None and fal.__class__.__name__ == "FalImageProvider"


def test_write_thumbnails_uses_media_provider_for_three_variants_and_falls_back_on_partial_failure(tmp_path):
    _sharp_scene_image(tmp_path / "media" / "v0.png", (30, 80, 150), (240, 180, 50))
    tl = Timeline(
        duration_ms=3000,
        assets=[Asset(id="visual_00", kind="image", path="media/v0.png", sha256="0" * 64, provenance=_prov())],
        items=[VisualClip(asset_id="visual_00", start_ms=0, duration_ms=3000)],
    )
    (tmp_path / "script.json").write_text(
        json.dumps(
            {
                "title": "Why Bridges Hum in the Wind",
                "sentences": ["Wind vortices pull on suspension cables.", "Engineers tune dampers to stop the sway."],
                "search_terms": ["suspension bridge wind"],
            }
        )
    )
    fake_media = FakeAIMediaProvider(fail_indices={1})  # Variant 2 (index 1) fails -> falls back to video frame
    variants = write_thumbnails(
        tmp_path,
        tl,
        title="Why Bridges Hum in the Wind",
        settings=Settings(script_provider="deterministic"),
        media=fake_media,
    )
    assert len(fake_media.calls) == VARIANT_COUNT == 3
    # Each call got a distinct framing prompt.
    prompts = [q for q, *_ in fake_media.calls]
    assert len(set(prompts)) == 3
    assert all(FRAMINGS[i] in prompts[i] for i in range(3))

    assert len(variants) == 3
    assert [v["source"] for v in variants] == ["ai", "frame", "ai"]
    for i, v in enumerate(variants, start=1):
        land_file = tmp_path / f"thumbnail-{i}.jpg"
        vert_file = tmp_path / f"thumbnail-{i}-vertical.jpg"
        assert v["landscape"]["file"] == land_file.name
        assert v["vertical"]["file"] == vert_file.name
        with Image.open(land_file) as im_l, Image.open(vert_file) as im_v:
            assert im_l.format == "JPEG" and im_l.size == (1280, 720)
            assert im_v.format == "JPEG" and im_v.size == (1080, 1920)


# --- write_bundle, files API, and CLI (`video-studio show`) -----------------------------------------------------


def test_write_bundle_creates_all_thumbnail_variants_and_exposes_them_in_downloads_and_cli(tmp_path, monkeypatch):
    for i, col in enumerate([(30, 80, 150), (140, 40, 70), (25, 120, 80)]):
        _sharp_scene_image(tmp_path / "media" / f"v{i}.png", col, (245, 210, 70))
    tl = Timeline(
        duration_ms=6000,
        assets=[
            Asset(id=f"visual_0{i}", kind="image", path=f"media/v{i}.png", sha256="0" * 64, provenance=_prov())
            for i in range(3)
        ],
        items=[VisualClip(asset_id=f"visual_0{i}", start_ms=i * 2000, duration_ms=2000) for i in range(3)],
    )
    (tmp_path / "timeline.json").write_text(tl.model_dump_json())
    (tmp_path / "script.json").write_text(
        json.dumps(
            {
                "title": "How Coral Reefs Glow at Night",
                "sentences": [
                    "Corals absorbing blue light re-emit neon green and orange.",
                    "That glow shields symbiotic algae from harsh rays.",
                    "Divers see an underwater galaxy after dusk.",
                ],
                "search_terms": ["coral reef fluorescence", "underwater glow", "night dive reef"],
            }
        )
    )

    write_bundle(tmp_path, Settings(script_provider="deterministic", metadata_llm="off"))
    meta = json.loads((tmp_path / "metadata.json").read_text())
    assert len(meta["thumbnails"]) == 3
    for name in THUMBNAIL_FILES:
        assert name in DOWNLOADABLE
        assert DOWNLOADABLE[name] == "image/jpeg"
        assert (tmp_path / name).is_file()
    assert set(THUMBNAIL_FILES) <= set(available_downloads(tmp_path))

    # All 3 landscape variants and all 3 vertical variants are visually distinct.
    land_hashes = {hashlib.sha256((tmp_path / f"thumbnail-{i}.jpg").read_bytes()).hexdigest() for i in (1, 2, 3)}
    vert_hashes = {
        hashlib.sha256((tmp_path / f"thumbnail-{i}-vertical.jpg").read_bytes()).hexdigest() for i in (1, 2, 3)
    }
    assert len(land_hashes) == 3
    assert len(vert_hashes) == 3

    # CLI `video-studio show` lists the thumbnails in plain words.
    from rich.console import Console

    console = Console(width=140, color_system=None, force_terminal=False, record=True)
    monkeypatch.setattr(cli, "_console", lambda: console)
    monkeypatch.setattr(tui, "waveform", lambda *_a, **_k: None)
    monkeypatch.setattr(tui, "extract_frames", lambda *_a, **_k: [])

    (tmp_path / "output.mp4").write_bytes(b"\x00\x00mp4")
    (tmp_path / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\ncoral\n")

    class LocalJobClient:
        def job(self, job_id):
            return {
                "id": job_id,
                "topic": "How Coral Reefs Glow at Night",
                "template": "bold",
                "status": "succeeded",
                "result": {
                    "title": "How Coral Reefs Glow at Night",
                    "width": 1080,
                    "height": 1920,
                    "duration_ms": 6000,
                    "video_codec": "h264",
                    "audio_codec": "aac",
                    "scenes": 3,
                    "captions": 1,
                    "size_bytes": 500_000,
                    "sha256": "ab" * 32,
                },
            }

        def files(self, job_id):
            return {name: f"http://local/{name}" for name in available_downloads(tmp_path)}

        def download(self, url, dest: Path):
            dest.parent.mkdir(parents=True, exist_ok=True)
            name = url.rsplit("/", 1)[-1]
            dest.write_bytes((tmp_path / name).read_bytes())
            return dest

    monkeypatch.setattr(cli, "_client", lambda: LocalJobClient())
    out_dir = tmp_path / "shown"
    assert cli.main(["show", "job-coral", "--out", str(out_dir)]) == 0
    rendered = console.export_text()
    assert "Thumbnail 1 (1280x720)" in rendered
    assert "Thumbnail 2 (1280x720)" in rendered
    assert "Thumbnail 3 (1280x720)" in rendered
    assert "Vertical thumbnail 1 (1080x1920)" in rendered
    assert "Vertical thumbnail 2 (1080x1920)" in rendered
    assert "Vertical thumbnail 3 (1080x1920)" in rendered
    assert "thumbnail-1.jpg" in rendered and "thumbnail-3-vertical.jpg" in rendered


# --- real local render of 3 variants from a playable video (no paid calls) --------------------------------------


@pytest.mark.render
def test_real_local_video_render_produces_three_thumbnail_variants_in_both_sizes(tmp_path):
    from video_studio.pipeline import build_providers, run_pipeline

    settings = Settings(
        data_dir=tmp_path / "data",
        script_provider="deterministic",
        media_provider="procedural",
        tts_provider="espeak",
        metadata_llm="off",
        pexels_api_key="",
        pixabay_api_key="",
    )
    job_dir = tmp_path / "real_job"
    summary = run_pipeline("Why lighthouses use Fresnel lenses", job_dir, build_providers(settings), settings)
    assert (job_dir / "output.mp4").is_file()
    assert summary["width"] == 1080 and summary["height"] == 1920

    write_bundle(job_dir, settings)
    meta = json.loads((job_dir / "metadata.json").read_text())
    assert len(meta["thumbnails"]) == 3

    for i in (1, 2, 3):
        land = job_dir / f"thumbnail-{i}.jpg"
        vert = job_dir / f"thumbnail-{i}-vertical.jpg"
        assert land.is_file() and vert.is_file()
        with Image.open(land) as im_l, Image.open(vert) as im_v:
            assert im_l.format == "JPEG" and im_l.size == (1280, 720)
            assert im_v.format == "JPEG" and im_v.size == (1080, 1920)
