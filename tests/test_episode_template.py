"""Episode templates can be rebound and retimed without changing their source."""

import importlib.util
import json
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1] / "examples" / "moon-in-a-bowl"


def load_builder():
    spec = importlib.util.spec_from_file_location("example_episode_builder", KIT / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_prior_covers_the_composition_and_retimes_each_selected_section():
    template = json.loads((KIT / "moon-in-a-bowl.json").read_text())
    original = json.dumps(template)
    builder = load_builder()
    parts = [{"use": section["id"]} for section in template["sections"]]
    clips, signals, frames = builder.bind(template, {"version": 1, "title": "Original pacing", "sections": parts})
    assert len(clips) == 85 and frames == 20160
    assert sum(shot["frames"] for shot in clips) == frames
    assert len({shot["slot"] for shot in clips}) == 44
    assert len([cue for cue in signals if cue["type"] == "section"]) == 16
    other = json.loads((KIT / "next-episode.example.json").read_text())
    shorter, cues, frames = builder.bind(template, other)
    assert frames == 168 and len(shorter) == 5
    assert shorter[2]["start"] == 72
    assert any(cue["type"] == "cue" and cue["frame"] == 103 for cue in cues)
    assert shorter[-1]["start"] + shorter[-1]["frames"] == frames
    assert json.dumps(template) == original


@pytest.mark.parametrize("overrides", [{"shot-003": 200}, {"shot-003": 0}, {"missing": 72}])
def test_invalid_cue_boundaries_are_refused(overrides):
    template = json.loads((KIT / "moon-in-a-bowl.json").read_text())
    episode = json.loads((KIT / "next-episode.example.json").read_text())
    episode["sections"][0]["cut_frames"] = overrides
    with pytest.raises(ValueError, match="cut|Cuts"):
        load_builder().bind(template, episode)
