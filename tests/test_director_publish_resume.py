"""A completed director checkpoint must not bypass the publication gate on resume."""

import json
from types import SimpleNamespace

import pytest

from tests import director_fixtures as fx
from tests.test_director_runner import _run, fast_render as fast_render
from video_studio.director import assemble
from video_studio.director.models import FinalQA, Published
from video_studio.director.runner import GateFailed, _check_cached_publish


@pytest.mark.parametrize("defect", ["none", "output", "timeline", "captions", "old_qa", "null_publish"])
def test_cached_publish_rechecks_manifest_and_binding(tmp_path, defect):
    ctx = SimpleNamespace(job_dir=tmp_path, sheet=None, artifacts={})
    files = assemble._publish_files(ctx)
    for name in files:
        (tmp_path / name).write_text("fixture")
    ctx.artifacts["publish"] = Published(files=files, sidecar_sha256=assemble._publish_sidecar_hashes(tmp_path, files))
    ctx.artifacts["final_qa"] = FinalQA(media={"artifact_sha256": assemble._qa_artifact_hashes(tmp_path)})
    if defect in {"output", "timeline"}:
        name = "output.mp4" if defect == "output" else "timeline.json"
        (tmp_path / name).write_text("different bytes")
    elif defect == "captions":
        (tmp_path / "captions.srt").unlink()
    elif defect == "old_qa":
        ctx.artifacts["final_qa"].media.clear()
    elif defect == "null_publish":
        ctx.artifacts["publish"] = None
    if defect == "none":
        _check_cached_publish(ctx, 1)
    else:
        with pytest.raises(GateFailed) as exc:
            _check_cached_publish(ctx, 1)
        assert exc.value.stage == "publish" and not exc.value.retryable


@pytest.mark.parametrize("defect", ["none", "output", "captions", "old_qa"])
def test_completed_director_resume_revalidates_publication(tmp_path, fast_render, defect):
    summary, _, job = _run(tmp_path, fx.scripted())
    state_file = job / "director" / "state.json"
    before = json.loads(state_file.read_text())
    if defect == "output":
        (job / "output.mp4").write_bytes(b"different nonempty video")
    elif defect == "captions":
        (job / "captions.srt").unlink()
    elif defect == "old_qa":
        qa_path = job / "director" / "14_final_qa.json"
        qa = json.loads(qa_path.read_text())
        qa["media"].pop("artifact_sha256")
        qa_path.write_text(json.dumps(qa))
    seen = []
    if defect == "none":
        resumed, chat, _ = _run(tmp_path, [], on_stage=seen.append)
        assert resumed["sha256"] == summary["sha256"] and chat.calls == []
    else:
        with pytest.raises(GateFailed) as exc:
            _run(tmp_path, [], on_stage=seen.append)
        assert exc.value.stage == "publish" and not exc.value.retryable
        assert json.loads(state_file.read_text())["failed"]["stage"] == "publish"
    assert seen == []
    after = json.loads(state_file.read_text())
    assert after["usage"] == before["usage"]
    assert after["stages"] == before["stages"]
    if defect == "output":
        assert (job / "output.mp4").read_bytes() == b"different nonempty video"
    elif defect == "captions":
        assert not (job / "captions.srt").exists()


@pytest.mark.parametrize(
    "defect",
    [
        "none",
        "captions.srt",
        "media.json",
        "script.json",
        "narration.json",
        "research.json",
        "verification.json",
        "description.txt",
        "missing_binding",
        "partial_binding",
        "extra_binding",
    ],
)
def test_cached_publish_rejects_changed_nonempty_sidecars(tmp_path, defect):
    ctx = SimpleNamespace(job_dir=tmp_path, sheet=object(), artifacts={})
    files = assemble._publish_files(ctx)
    for name in files:
        (tmp_path / name).write_text("fixture")
    (tmp_path / "script.json").write_text(json.dumps({"title": "T", "sentences": ["A"], "claims": [["c1"]]}))
    (tmp_path / "verification.json").write_text(
        json.dumps({"passed": True, "final": {"title": "T", "sentences": [{"text": "A", "claims": ["c1"]}]}})
    )
    binding = assemble._publish_sidecar_hashes(tmp_path, files)
    ctx.artifacts["final_qa"] = FinalQA(media={"artifact_sha256": assemble._qa_artifact_hashes(tmp_path)})
    if defect == "missing_binding":
        binding.clear()
    elif defect == "partial_binding":
        binding.pop("media.json")
    elif defect == "extra_binding":
        binding["unexpected.json"] = "abc"
    elif defect != "none":
        # Even a still-valid research/script JSON with unchanged approved claims must match the export.
        with (tmp_path / defect).open("a") as f:
            f.write(" ")
    ctx.artifacts["publish"] = Published(files=files, sidecar_sha256=binding)
    if defect == "none":
        _check_cached_publish(ctx, 1)
    else:
        with pytest.raises(GateFailed, match="sidecars differ") as exc:
            _check_cached_publish(ctx, 1)
        assert exc.value.stage == "publish" and not exc.value.retryable
