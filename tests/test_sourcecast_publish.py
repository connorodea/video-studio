"""Tests for publishing source shorts (src/video_studio/sourcecast_publish.py): no render, no network."""

import json

import pytest

from video_studio import sourcecast_publish as sp


def _queue(tmp_path, run="run1", titles=("One", "Two"), rejected=True):
    out = tmp_path / "queue" / run
    (out / "investing").mkdir(parents=True)
    shorts = []
    for t in titles:
        rel = f"investing/{t.lower()}.txt"
        (out / rel).write_text(f"[chart] Script for {t}.\n")
        shorts.append(
            {"title": t, "channel": "investing", "source_quote": f"quote {t}", "accepted": True, "script": rel}
        )
    if rejected:
        shorts.append({"title": "Bad", "channel": "debt", "source_quote": "x", "accepted": False, "script": None})
    (out / "manifest.json").write_text(json.dumps({"shorts": shorts}))
    return tmp_path / "queue"


def _run(queue, tmp_path, uploads, **kw):
    def render(item, job_dir):
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "output.mp4").write_bytes(b"video")
        return job_dir / "output.mp4"

    def upload(video, body):
        uploads.append(body)
        return f"id{len(uploads)}"

    kw.setdefault("probe_fn", lambda _p: (1080, 1920, 31000))
    return sp.publish_next(queue, tmp_path / "work", render_fn=render, upload_fn=upload, **kw)


def test_uploads_one_pending_short_and_records_it(tmp_path):
    queue, uploads = _queue(tmp_path), []
    result = _run(queue, tmp_path, uploads)

    assert [u["title"] for u in result["uploaded"]] == ["One"]
    assert result["uploaded"][0]["url"] == "https://www.youtube.com/shorts/id1"
    assert result["remaining"] == 1 and result["outcome_unknown"] == []
    body = uploads[0]
    assert body["status"]["privacyStatus"] == "private"
    assert (
        body["snippet"]["title"] == "One #Shorts" and 'From the source: "quote One"' in body["snippet"]["description"]
    )
    ledger = json.loads((queue / sp.LEDGER).read_text())
    assert [e["state"] for e in ledger.values()] == ["uploaded"]


def test_a_short_is_never_uploaded_twice(tmp_path):
    queue, uploads = _queue(tmp_path), []
    _run(queue, tmp_path, uploads, limit=5)
    again = _run(queue, tmp_path, uploads, limit=5)

    assert len(uploads) == 2 and again["uploaded"] == [] and again["remaining"] == 0


def test_the_same_script_in_two_runs_is_one_short(tmp_path):
    queue = _queue(tmp_path, "run1", titles=("One",))
    _queue(tmp_path, "run2", titles=("One",))
    assert len(sp.pending(queue)) == 1


def test_a_crashed_upload_is_reported_and_not_retried(tmp_path):
    queue, uploads = _queue(tmp_path, titles=("One",), rejected=False), []

    def lost(video, body):
        raise RuntimeError("connection lost")

    with pytest.raises(RuntimeError):
        sp.publish_next(
            queue, tmp_path / "work", render_fn=lambda i, d: d, upload_fn=lost, probe_fn=lambda _p: (1080, 1920, 30000)
        )
    result = _run(queue, tmp_path, uploads)

    assert uploads == [] and result["uploaded"] == []
    assert [s["title"] for s in result["outcome_unknown"]] == ["One"]


def test_a_render_that_is_not_a_short_is_refused_before_upload(tmp_path):
    queue, uploads = _queue(tmp_path), []
    with pytest.raises(sp.PublishRefused):
        _run(queue, tmp_path, uploads, probe_fn=lambda _p: (1920, 1080, 30000))
    assert uploads == [] and not (queue / sp.LEDGER).exists()


def test_channel_filter_and_rejected_scripts(tmp_path):
    queue = _queue(tmp_path)
    assert [i.title for i in sp.pending(queue)] == ["One", "Two"]
    assert sp.pending(queue, channel="debt") == []


def test_load_token_keeps_the_scopes_the_token_was_granted(tmp_path):
    from video_studio.youtube import PublishError

    token = tmp_path / "token.json"
    info = {
        "refresh_token": "r",
        "client_id": "c",
        "client_secret": "s",
        "scopes": ["https://www.googleapis.com/auth/youtube"],
    }
    token.write_text(json.dumps(info))
    assert sp.load_token(token).scopes == ["https://www.googleapis.com/auth/youtube"]

    token.write_text(json.dumps({**info, "refresh_token": ""}))
    with pytest.raises(PublishError):
        sp.load_token(token)
    with pytest.raises(PublishError):
        sp.load_token(tmp_path / "missing.json")
