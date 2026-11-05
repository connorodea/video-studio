"""Function-tool dispatch: dry run by default, real pipeline only with execute, upload refused.
The AnimationUnlimited pipeline (video_studio.animation.cli.main) is mocked; nothing is rendered."""

from __future__ import annotations

import asyncio
import pathlib

import pytest

from video_studio.animation.planner.tools import (
    FUNCTION_NAME,
    UPLOAD_REFUSAL,
    function_parameters,
    make_tool_handler,
)


def _args(**overrides):
    args = {
        "video_topic": "the moment you know it is already done",
        "script": "Narration line one. Narration line two.",
        "voice_over": "",
        "background_music": "",
        "visual_assets": [],
        "upload_channel": "",
    }
    args.update(overrides)
    return args


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _recording_main(calls, rc=0):
    def fake_main(argv):
        calls.append(list(argv))
        script_index = argv.index("--script") if "--script" in argv else None
        if script_index is not None:
            calls.append(("script-text", open(argv[script_index + 1], encoding="utf-8").read()))
        return rc

    return fake_main


def test_function_name_matches_shipped_definition():
    assert function_parameters()["required"] == [
        "video_topic",
        "script",
        "voice_over",
        "background_music",
        "visual_assets",
        "upload_channel",
    ]


def test_dry_run_is_the_default_and_runs_nothing(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    handler = make_tool_handler(execute=False)
    result = asyncio.run(handler(_args()))

    assert calls == []
    assert not (in_tmp / "out").exists()
    assert result["dry_run"] is True
    assert result["would_run"][:3] == ["au", "make", "the moment you know it is already done"]
    assert "--backend" in result["would_run"] and "preview" in result["would_run"]


def test_execute_runs_pipeline_with_script_file(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    result = asyncio.run(make_tool_handler(execute=True)(_args()))

    argv = calls[0]
    assert argv[:2] == ["make", "the moment you know it is already done"]
    assert argv[argv.index("--backend") + 1] == "preview"
    assert argv[argv.index("--max-images") + 1] == "8"
    script_path = argv[argv.index("--script") + 1]
    assert script_path.endswith(".txt") and pathlib.Path(script_path).parts[0] == "out"
    assert calls[1] == ("script-text", "Narration line one. Narration line two.")
    assert result["ok"] is True and result["exit_code"] == 0


def test_execute_without_script_omits_the_flag(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    asyncio.run(make_tool_handler(execute=True)(_args(script="   ")))
    assert "--script" not in calls[0]


def test_each_execute_writes_a_new_script_file(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    handler = make_tool_handler(execute=True)
    asyncio.run(handler(_args(script="first")))
    asyncio.run(handler(_args(script="second")))
    paths = [c[c.index("--script") + 1] for c in calls if isinstance(c, list) and "--script" in c]
    assert len(paths) == 2 and paths[0] != paths[1]
    assert open(paths[0], encoding="utf-8").read() == "first"


def test_upload_is_always_refused(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    for execute in (False, True):
        result = asyncio.run(make_tool_handler(execute=execute)(_args(upload_channel="UCabc123")))
        assert result["uploaded"] is False
        assert result["reason"] == "upload not implemented"
        assert any("upload_channel ignored" in note for note in result["notes"])
    assert all("upload" not in " ".join(c) for c in calls if isinstance(c, list))
    assert UPLOAD_REFUSAL == {"uploaded": False, "reason": "upload not implemented"}


def test_unsupported_inputs_are_reported_not_pretended(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    result = asyncio.run(
        make_tool_handler(execute=False)(
            _args(
                voice_over="https://example.com/vo.mp3",
                visual_assets=["https://example.com/a.png"],
                background_music="https://example.com/bed.mp3",
            )
        )
    )
    notes = " ".join(result["notes"])
    assert "voice_over ignored" in notes
    assert "visual_assets ignored" in notes
    assert "background_music ignored" in notes


def test_local_background_music_is_passed_to_the_pipeline(in_tmp, monkeypatch):
    from video_studio.animation import cli

    bed = in_tmp / "bed.mp3"
    bed.write_bytes(b"not really audio")
    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    asyncio.run(make_tool_handler(execute=True)(_args(background_music=str(bed))))
    argv = calls[0]
    assert argv[argv.index("--music") + 1] == str(bed)


def test_invalid_arguments_never_reach_the_pipeline(in_tmp, monkeypatch):
    from video_studio.animation import cli

    calls = []
    monkeypatch.setattr(cli, "main", _recording_main(calls))
    handler = make_tool_handler(execute=True)

    missing = _args()
    del missing["video_topic"]
    assert asyncio.run(handler(missing))["ok"] is False

    extra = _args(unexpected="x")
    assert asyncio.run(handler(extra))["ok"] is False

    wrong_type = _args(visual_assets="not-a-list")
    result = asyncio.run(handler(wrong_type))
    assert result["ok"] is False and "visual_assets must be an array" in result["error"]

    blank_topic = _args(video_topic="   ")
    assert asyncio.run(handler(blank_topic))["ok"] is False

    assert calls == []


def test_pipeline_exception_is_reported_to_the_agent(in_tmp, monkeypatch):
    from video_studio.animation import cli

    def boom(argv):
        raise RuntimeError("OPENROUTER_API_KEY missing")

    monkeypatch.setattr(cli, "main", boom)
    result = asyncio.run(make_tool_handler(execute=True)(_args()))
    assert result["ok"] is False
    assert "RuntimeError" in result["error"]
    assert result["uploaded"] is False


def test_nonzero_pipeline_exit_is_not_success(in_tmp, monkeypatch):
    from video_studio.animation import cli

    monkeypatch.setattr(cli, "main", _recording_main([], rc=1))
    result = asyncio.run(make_tool_handler(execute=True)(_args()))
    assert result["ok"] is False and result["exit_code"] == 1


def test_tool_name_constant():
    assert FUNCTION_NAME == "faceless_youtube_video_automation"
