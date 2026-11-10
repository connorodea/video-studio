"""SEO metadata off-switch, finisher provenance in metadata.json, `video-studio show` display, and docs checks."""

import json
import re
import uuid
from pathlib import Path

import pytest
from PIL import Image
from rich.console import Console

from video_studio import cli, tui
from video_studio.config import Settings
from video_studio.timeline import Asset, Caption, CaptionStyle, Provenance, Timeline, VisualClip

FORBIDDEN_JARGON = re.compile(r"\b(?:job|jobs|render|rendered|rendering|tenant|tenants|api key|api keys)\b", re.I)


def _render_table(renderable) -> str:
    c = Console(width=120, record=True, color_system=None)
    c.print(renderable)
    return c.export_text()


def _base_result(**extra) -> dict:
    return {
        "title": "Solar vs Coal",
        "width": 1080,
        "height": 1920,
        "duration_ms": 36_000,
        "video_codec": "h264",
        "audio_codec": "aac",
        "scenes": 3,
        "captions": 3,
        "size_bytes": 2_400_000,
        "sha256": "ab" * 32,
        **extra,
    }


def _write_sample_timeline(directory: Path) -> Timeline:
    (directory / "media").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (720, 1280), (30, 90, 160)).save(directory / "media" / "v0.png")
    cues = [
        (0, 12_000, "Solar capacity grew rapidly across windy plains"),
        (12_000, 24_000, "Battery storage balanced evening household demand"),
        (24_000, 36_000, "Clean grids lowered monthly utility bills"),
    ]
    tl = Timeline(
        duration_ms=36_000,
        assets=[
            Asset(
                id="visual_00",
                kind="image",
                path="media/v0.png",
                sha256="0" * 64,
                provenance=Provenance(source="test", license="generated"),
            )
        ],
        items=[VisualClip(asset_id="visual_00", start_ms=0, duration_ms=36_000)]
        + [Caption(text=t, start_ms=s, duration_ms=e - s) for s, e, t in cues],
        caption_style=CaptionStyle(font_size=80, text_color="#FFFF00", box_color=None),
    )
    (directory / "timeline.json").write_text(tl.model_dump_json(), encoding="utf-8")
    (directory / "script.json").write_text(
        json.dumps(
            {
                "title": "How grids store sunshine",
                "sentences": [t + "." for _, _, t in cues],
                "search_terms": ["solar panels", "battery storage"],
            }
        ),
        encoding="utf-8",
    )
    (directory / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:12,000\nSolar\n", encoding="utf-8")
    (directory / "output.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    return tl


def _with_seo_metadata(settings: Settings, enabled: bool) -> Settings:
    copy = settings.model_copy(deep=True)
    object.__setattr__(copy, "seo_metadata", enabled)
    return copy


def test_summary_table_displays_tags_chapters_and_finisher(tmp_path):
    meta_path = tmp_path / "metadata.json"
    meta_path.write_text(
        json.dumps(
            {
                "title": "Solar vs Coal",
                "tags": ["solar", "storage", "grids"],
                "chapters": [
                    {"start_ms": 0, "title": "Hook"},
                    {"start_ms": 12_000, "title": "Why it matters"},
                    {"start_ms": 25_000, "title": "Takeaway"},
                ],
            }
        ),
        encoding="utf-8",
    )
    mp4_path = tmp_path / "output.mp4"
    mp4_path.write_bytes(b"mp4")

    out = _render_table(
        tui.summary_table(
            _base_result(finisher={"finisher": "ffmpeg", "finisher_reason": "Resolve unreachable"}),
            {"output.mp4": mp4_path, "metadata.json": meta_path},
        )
    )
    assert "Tags" in out
    assert "solar, storage, grids" in out
    assert "Chapters" in out
    assert "0:00 Hook · 0:12 Why it matters · 0:25 Takeaway" in out
    assert "FFmpeg" in out
    assert FORBIDDEN_JARGON.search(out) is None, f"forbidden jargon in summary_table: {out}"

    # Finisher in metadata.json (Resolve) is also displayed cleanly, and 'off' omits the finisher row.
    meta_path.write_text(
        json.dumps({"tags": ["solar"], "chapters": [], "finisher": {"finisher": "resolve"}}),
        encoding="utf-8",
    )
    resolve_out = _render_table(tui.summary_table(_base_result(), {"metadata.json": str(meta_path)}))
    assert "DaVinci Resolve" in resolve_out
    assert "Chapters" not in resolve_out

    off_out = _render_table(
        tui.summary_table(_base_result(finisher={"finisher": "off", "finisher_reason": "disabled"}), {})
    )
    assert "FFmpeg" not in off_out and "DaVinci Resolve" not in off_out


def test_summary_table_handles_corrupt_or_missing_metadata(tmp_path):
    bad = tmp_path / "metadata.json"
    bad.write_text("{broken json", encoding="utf-8")
    out = _render_table(tui.summary_table(_base_result(), {"metadata.json": bad}))
    assert "Solar vs Coal" in out
    assert "Tags" not in out and "Chapters" not in out

    non_dict = tmp_path / "list_meta.json"
    non_dict.write_text("[1, 2, 3]", encoding="utf-8")
    out2 = _render_table(tui.summary_table(_base_result(), {"metadata.json": non_dict}))
    assert "Tags" not in out2 and "Chapters" not in out2


def test_cli_show_displays_seo_tags_chapters_and_finisher(tmp_path, monkeypatch, capsys):
    console = Console(width=120, color_system=None, force_terminal=False)
    monkeypatch.setattr(cli, "_console", lambda: console)
    monkeypatch.setattr(tui, "waveform", lambda *a, **k: None)
    monkeypatch.setattr(tui, "extract_frames", lambda *a, **k: [])

    meta_bytes = json.dumps(
        {
            "title": "How tides work",
            "tags": ["tides", "moon", "ocean"],
            "chapters": [
                {"start_ms": 0, "title": "Lunar Pull"},
                {"start_ms": 12_000, "title": "High Tide"},
                {"start_ms": 25_000, "title": "Spring Tides"},
            ],
            "finisher": {"finisher": "ffmpeg", "finisher_reason": "FFmpeg local"},
        }
    ).encode("utf-8")
    timeline_bytes = json.dumps({"duration_ms": 36_000, "items": []}).encode("utf-8")

    class FakeShowClient:
        def job(self, _id):
            return {
                "id": "abcd1234-5678",
                "topic": "How tides work",
                "status": "succeeded",
                "result": _base_result(title="How tides work"),
            }

        def files(self, _id):
            return {
                "output.mp4": "http://x/f/output.mp4",
                "timeline.json": "http://x/f/timeline.json",
                "captions.srt": "http://x/f/captions.srt",
                "metadata.json": "http://x/f/metadata.json",
            }

        def download(self, url, dest: Path):
            dest.parent.mkdir(parents=True, exist_ok=True)
            name = Path(url).name
            payloads = {
                "output.mp4": b"\x00\x00mp4",
                "timeline.json": timeline_bytes,
                "captions.srt": b"1\n00:00:00,000 --> 00:00:02,000\nTides\n",
                "metadata.json": meta_bytes,
            }
            dest.write_bytes(payloads[name])
            return dest

    monkeypatch.setattr(cli, "_client", lambda: FakeShowClient())
    out_dir = tmp_path / "downloads"
    assert cli.main(["show", "abcd1234-5678", "--out", str(out_dir)]) == 0
    out = capsys.readouterr().out
    assert "tides, moon, ocean" in out
    assert "0:00 Lunar Pull · 0:12 High Tide · 0:25 Spring Tides" in out
    assert "FFmpeg" in out
    assert FORBIDDEN_JARGON.search(out) is None, f"forbidden jargon in `video-studio show`: {out}"


def test_cli_render_writes_seo_metadata_and_finisher_and_respects_off_switch(tmp_path, monkeypatch, capsys):
    base_settings = Settings(script_provider="deterministic", metadata_llm="off")
    monkeypatch.setattr("video_studio.pipeline.build_providers", lambda s, **kw: None)
    monkeypatch.setattr("video_studio.voices.check_choice", lambda s, v: None)

    def fake_run(topic, out, providers, settings, on_stage=None, **kw):
        _write_sample_timeline(Path(out))
        return {
            "scenes": 3,
            "duration_ms": 36_000,
            "finisher": {"finisher": "ffmpeg", "finisher_reason": "FFmpeg local"},
        }

    monkeypatch.setattr("video_studio.pipeline.run_pipeline", fake_run)

    # 1. Default (seo_metadata=True): writes metadata.json with tags, chapters, and finisher.
    monkeypatch.setattr("video_studio.config.get_settings", lambda: _with_seo_metadata(base_settings, True))
    out_on = tmp_path / "on"
    assert cli.main(["render", "How grids store sunshine", "--out", str(out_on)]) == 0
    printed_on = json.loads(capsys.readouterr().out)
    assert "metadata" in printed_on
    meta = json.loads((out_on / "metadata.json").read_text(encoding="utf-8"))
    assert meta["tags"] and len(meta["chapters"]) >= 3
    assert meta["finisher"] == {"finisher": "ffmpeg", "finisher_reason": "FFmpeg local"}
    assert not (out_on / "metadata.json.tmp").exists()

    # 2. Explicit off switch (seo_metadata=False): skips metadata.json.
    monkeypatch.setattr("video_studio.config.get_settings", lambda: _with_seo_metadata(base_settings, False))
    out_off = tmp_path / "off"
    assert cli.main(["render", "How grids store sunshine", "--out", str(out_off)]) == 0
    printed_off = json.loads(capsys.readouterr().out)
    assert "metadata" not in printed_off
    assert not (out_off / "metadata.json").exists()

    # 3. Bundle failure logs a warning and never fails the command.
    monkeypatch.setattr("video_studio.config.get_settings", lambda: _with_seo_metadata(base_settings, True))
    monkeypatch.setattr("video_studio.metadata.write_bundle", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    out_err = tmp_path / "err"
    assert cli.main(["render", "How grids store sunshine", "--out", str(out_err)]) == 0
    capsys.readouterr()


@pytest.mark.db
def test_jobs_execute_gates_seo_metadata_and_persists_finisher(database, tmp_path, monkeypatch):
    from video_studio import jobs
    from video_studio.db import Job, JobStatus, create_tenant, session_scope
    from video_studio.pipeline import Providers
    from video_studio.storage import job_dir

    with session_scope() as db:
        tenant, _ = create_tenant(db, "seo-gate", "business")
        tenant_id = tenant.id
        job_on = Job(tenant_id=tenant_id, topic="Solar storage", template="bold")
        job_off = Job(tenant_id=tenant_id, topic="Solar storage off", template="bold")
        db.add_all([job_on, job_off])
        db.flush()
        id_on, id_off = job_on.id, job_off.id

    def fake_run(topic, directory, providers, settings, **kw):
        _write_sample_timeline(directory)
        return {
            **_base_result(title=topic),
            "finisher": {"finisher": "ffmpeg", "finisher_reason": "Resolve unavailable"},
        }

    monkeypatch.setattr(jobs, "run_pipeline", fake_run)
    dummy_providers = Providers(script=None, media=None, tts=None)  # type: ignore[arg-type]
    base = Settings(data_dir=tmp_path / "data", script_provider="deterministic", metadata_llm="off")

    status_on = jobs.execute(id_on, _with_seo_metadata(base, True), dummy_providers, final_attempt=True)
    assert status_on == JobStatus.SUCCEEDED
    dir_on = job_dir(base.data_dir, tenant_id, id_on)
    meta_on = json.loads((dir_on / "metadata.json").read_text(encoding="utf-8"))
    assert meta_on["tags"] and len(meta_on["chapters"]) >= 3
    assert meta_on["finisher"] == {"finisher": "ffmpeg", "finisher_reason": "Resolve unavailable"}
    assert not (dir_on / "metadata.json.tmp").exists()

    status_off = jobs.execute(id_off, _with_seo_metadata(base, False), dummy_providers, final_attempt=True)
    assert status_off == JobStatus.SUCCEEDED
    dir_off = job_dir(base.data_dir, tenant_id, id_off)
    assert not (dir_off / "metadata.json").exists()
    with session_scope() as db:
        saved_off = db.get(Job, uuid.UUID(str(id_off)))
        assert saved_off is not None and "metadata" not in (saved_off.result or {})


def test_docs_list_what_every_video_gets_and_pass_grandparent_test():
    root = Path(__file__).resolve().parents[1]
    pipeline_doc = (root / "docs" / "pipeline" / "PIPELINE.md").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")

    assert "## What every video gets" in pipeline_doc
    assert "## What every video gets" in readme

    switches = (
        "VS_PIPELINE",
        "VS_DIRECTOR_MUSIC",
        "VS_BEAT_SYNC",
        "VS_SEO_METADATA",
        "VS_CHART_INSERT",
        "VS_FINISHER",
    )
    for var in switches:
        assert var in pipeline_doc, f"{var} missing from docs/pipeline/PIPELINE.md"
        assert var in readme, f"{var} missing from README.md"

    vs_pipeline_row = next(line for line in pipeline_doc.splitlines() if line.startswith("| `VS_PIPELINE`"))
    assert "| `director` |" in vs_pipeline_row and "`legacy`" in vs_pipeline_row

    # Extract the "What every video gets" section in README.md and enforce the Grandparent Test.
    match = re.search(r"^## What every video gets\n(.*?)(?=^## )", readme, flags=re.M | re.S)
    assert match is not None, "README.md missing '## What every video gets' section before next H2"
    section = match.group(1)
    assert FORBIDDEN_JARGON.search(section) is None, f"forbidden jargon in README 'What every video gets': {section}"
