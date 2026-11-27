"""Scene writing reuses the Director budget and falls back per beat."""

import json

import pytest

from tests import director_fixtures as fx
from video_studio.director.llm import Director, ReplayChat
from video_studio.illustrate.character import default_sheet
from video_studio.illustrate.compose_offline import SceneBeat, compose_offline
from video_studio.illustrate.scene_writer import LLMSceneWriter

BEAT = SceneBeat("Can a mirror show an idea?", 1)


class FailingChat(ReplayChat):
    def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
        raise TimeoutError("scripted connection timeout")


def test_llm_scene_uses_the_brief_sheet_and_budget():
    class BriefChat(ReplayChat):
        def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
            assert "Illustrator brief" in system and "head-curious" in system
            return super().structured(step, model, system, user, schema, budget, temperature, images)

    sheet = default_sheet()
    chat = BriefChat([{"step": "scene:2", "reply": {"fragment": '<use href="#head-happy"/>'}}])
    director = Director(chat, fx.config())
    assert LLMSceneWriter(director).write(BEAT, sheet) == '<use href="#head-happy"></use>'
    assert chat.calls == ["scene:2"]
    assert director.spent == pytest.approx(chat.cost)
    prompt = json.loads(chat.last_user["scene:2"])
    assert prompt["beat"] == BEAT.text and prompt["character_sheet"] == sheet.model_dump(mode="json")


@pytest.mark.parametrize(
    ("fragment", "error"),
    [
        ('<script>alert("unsafe")</script>', "UnsafeSvgError"),
        ('<use href="#head-happy" stroke-width="12"/>', "ValueError"),
        ("  ", "ValueError"),
    ],
)
def test_llm_scene_falls_back_after_rejected_markup(fragment, error, caplog):
    chat = ReplayChat([{"step": "scene:2", "reply": {"fragment": fragment}}])
    sheet = default_sheet()
    director = Director(chat, fx.config())
    assert LLMSceneWriter(director).write(BEAT, sheet) == compose_offline(BEAT, sheet)
    assert director.spent == pytest.approx(chat.cost)
    assert "fell back to offline composition" in caplog.text and error in caplog.text


def test_llm_scene_falls_back_after_provider_exception(caplog):
    sheet = default_sheet()
    writer = LLMSceneWriter(Director(FailingChat([]), fx.config()))
    assert writer.write(BEAT, sheet) == compose_offline(BEAT, sheet)
    assert "TimeoutError" in caplog.text


def test_llm_scene_falls_back_at_shared_cost_cap(caplog):
    chat = ReplayChat([])
    director = Director(chat, fx.config(max_usd=0.08))
    director.charge("script", "test", 0.04)
    sheet = default_sheet()
    assert LLMSceneWriter(director).write(BEAT, sheet) == compose_offline(BEAT, sheet)
    assert "CapReached" in caplog.text and not chat.calls
