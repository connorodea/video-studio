"""Real services by default (P0, Connor 2026-11-10): a provider setting left alone follows the keys a server has.

Narration is never the robot voice (espeak) and footage is never the plain backgrounds (procedural) unless a
setting names them explicitly. A job that would produce them is refused in one plain sentence; doctor fails.
The test environment sets the offline settings explicitly (tests/conftest.py), so these tests clear the
environment first and build Settings by hand.
"""

import os
from pathlib import Path

import pytest

from tests.test_cli_account import _doctor_client
from tests.test_cli_more import _out, console, use_client  # noqa: F401  (pytest fixtures)
from video_studio import cli
from video_studio.config import (
    NO_FOOTAGE,
    NO_VOICE,
    NO_VOICE_OR_FOOTAGE,
    Settings,
    get_settings,
    service_gap,
)
from video_studio.providers.base import MediaResult, ProviderError
from video_studio.timeline import Provenance

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def bare(monkeypatch, tmp_path):
    """Settings from the code defaults only: every VS_ variable from the test environment is removed."""
    for name in [k for k in os.environ if k.startswith("VS_")]:
        monkeypatch.delenv(name, raising=False)

    def make(**kwargs) -> Settings:
        return Settings(_env_file=None, data_dir=tmp_path, **kwargs)

    return make


@pytest.fixture
def voice_files(tmp_path) -> dict:
    """Kokoro's model and voices files, present on disk (the Docker image ships them)."""
    model, voices = tmp_path / "kokoro.onnx", tmp_path / "voices.bin"
    model.write_bytes(b"model")
    voices.write_bytes(b"voices")
    return {"kokoro_model": model, "kokoro_voices": voices}


# ---------------------------------------------------------------- auto-selection, one rule per setting


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({}, "deterministic"),
        ({"openrouter_api_key": "or"}, "openrouter"),
        ({"llm_base_url": "http://localhost:11434/v1", "llm_model": "qwen"}, "openai_compatible"),
        ({"openrouter_api_key": "or", "llm_base_url": "http://x/v1", "llm_model": "m"}, "openrouter"),
    ],
)
def test_script_writer_follows_the_key(bare, keys, expected):
    assert bare(**keys).script_provider == expected


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({}, "procedural"),
        # DEC-0003: AI images first (Replicate, then fal); free stock (Pixabay, then Pexels) is the fallback.
        ({"replicate_api_token": "r"}, "replicate"),
        ({"fal_api_key": "f"}, "fal"),
        ({"replicate_api_token": "r", "fal_api_key": "f"}, "replicate"),
        ({"pexels_api_key": "p", "replicate_api_token": "r"}, "replicate"),
        ({"pixabay_api_key": "x", "fal_api_key": "f"}, "fal"),
        ({"pixabay_api_key": "x", "replicate_api_token": "r"}, "replicate"),
        ({"pexels_api_key": "p"}, "pexels"),
        ({"pixabay_api_key": "x"}, "pixabay"),
        ({"pixabay_api_key": "x", "pexels_api_key": "p"}, "pixabay"),
    ],
)
def test_footage_follows_the_key(bare, keys, expected):
    assert bare(**keys).media_provider == expected


@pytest.mark.parametrize(
    "keys",
    [
        {},
        {"fish_api_key": "fk"},
        {"deepgram_api_key": "dg"},
        {"pexels_api_key": "p"},
        {"fish_api_key": "fk", "replicate_api_token": "r"},
        {"pexels_api_key": "p", "replicate_api_token": "r"},
    ],
)
def test_narration_never_auto_selects_espeak_or_kokoro(bare, keys):
    assert bare(**keys).tts_provider not in ("espeak", "kokoro")


def test_narration_prefers_fish_audio_when_its_key_is_set(bare):
    assert bare(fish_api_key="fk").tts_provider == "fish_audio"


def test_narration_is_deepgram_when_only_its_key_is_set(bare):
    assert bare(deepgram_api_key="dg").tts_provider == "deepgram"


def test_narration_prefers_fish_audio_over_deepgram_when_both_keys_are_set(bare):
    assert bare(fish_api_key="fk", deepgram_api_key="dg").tts_provider == "fish_audio"


@pytest.mark.parametrize("keys", [{}, {"pexels_api_key": "p"}, {"pexels_api_key": "p", "replicate_api_token": "r"}])
def test_no_voice_key_means_no_automatic_voice(bare, keys):
    settings = bare(**keys)
    assert settings.tts_provider == "auto"
    assert settings.is_automatic("tts_provider")


def test_kokoro_is_never_automatic_even_with_its_files_installed(bare, voice_files):
    settings = bare(pexels_api_key="p", **voice_files)
    assert settings.tts_provider == "auto"
    assert service_gap(settings) == NO_VOICE


@pytest.mark.parametrize(
    ("field", "explicit", "keys"),
    [
        ("script_provider", "deterministic", {"openrouter_api_key": "or"}),
        ("media_provider", "procedural", {"pexels_api_key": "p"}),
        ("media_provider", "fal", {"replicate_api_token": "r"}),
        ("tts_provider", "espeak", {"fish_api_key": "fk"}),
        ("tts_provider", "kokoro", {"fish_api_key": "fk"}),
    ],
)
def test_an_explicit_setting_always_wins(bare, field, explicit, keys):
    settings = bare(**{field: explicit}, **keys)
    assert getattr(settings, field) == explicit
    assert not settings.is_automatic(field)


def test_automatic_choices_are_recorded_as_automatic(bare):
    settings = bare(pexels_api_key="p")
    assert settings.is_automatic("script_provider")
    assert settings.is_automatic("media_provider")
    assert settings.is_automatic("tts_provider")


def test_literal_auto_is_the_same_as_leaving_it_unset(bare):
    assert bare(tts_provider="auto", fish_api_key="fk").tts_provider == "fish_audio"


# ---------------------------------------------------------------- refusal: no robot voice, no blank backgrounds


def test_no_keys_and_no_voice_files_is_refused_in_one_plain_sentence(bare):
    assert service_gap(bare()) == NO_VOICE_OR_FOOTAGE
    assert NO_VOICE_OR_FOOTAGE == (
        "Add a Fish Audio or Deepgram voice key and a footage key to make real videos: see docs/SETUP.md"
    )
    assert NO_VOICE == "Add a Fish Audio or Deepgram voice key, or install the voice files: see docs/SETUP.md"


def test_footage_key_with_voice_key_is_not_refused(bare):
    assert service_gap(bare(pexels_api_key="p", fish_api_key="fk")) is None


def test_voice_key_with_footage_key_is_not_refused_without_voice_files(bare):
    assert service_gap(bare(fish_api_key="fk", pexels_api_key="p")) is None


def test_missing_footage_key_alone_is_named(bare):
    assert service_gap(bare(fish_api_key="fk")) == NO_FOOTAGE


def test_missing_voice_key_alone_is_named(bare):
    assert service_gap(bare(pexels_api_key="p")) == NO_VOICE


def test_explicit_offline_settings_are_allowed_on_purpose(bare):
    assert service_gap(bare(media_provider="procedural", tts_provider="espeak")) is None


def test_explicit_offline_footage_still_needs_a_real_voice(bare):
    assert service_gap(bare(media_provider="procedural")) == NO_VOICE


@pytest.mark.parametrize("message", [NO_VOICE_OR_FOOTAGE, NO_FOOTAGE, NO_VOICE])
def test_refusal_text_uses_plain_words(message):
    lowered = message.lower()
    for banned in ("job", "render", "tenant", "api key", "procedural", "espeak"):
        assert banned not in lowered, banned
    assert message.endswith("see docs/SETUP.md")
    assert message.replace("docs/SETUP.md", "").count(".") == 0 and "\n" not in message


def test_build_providers_refuses_a_robot_video_with_the_plain_sentence(bare):
    from video_studio.pipeline import build_providers

    with pytest.raises(ProviderError) as err:
        build_providers(bare())
    assert str(err.value) == NO_VOICE_OR_FOOTAGE
    assert err.value.retryable is False


def test_build_providers_runs_offline_when_the_offline_settings_are_explicit(bare):
    from video_studio.pipeline import build_providers

    providers = build_providers(bare(media_provider="procedural", tts_provider="espeak"))
    assert providers.tts.name == "espeak"
    assert providers.media.name == "procedural"


def test_stock_visuals_without_a_footage_key_are_refused_not_robot(bare):
    from video_studio.pipeline import build_providers

    settings = bare(media_provider="replicate", replicate_api_token="r", fish_api_key="fk")
    with pytest.raises(ProviderError) as err:
        build_providers(settings, visuals="stock")
    assert "footage" in str(err.value).lower()
    assert "procedural" not in str(err.value).lower()


# ---------------------------------------------------------------- fallback: retry, then the next real provider


class _Media:
    def __init__(self, name: str, outcomes: list) -> None:
        self.name = name
        self._outcomes = list(outcomes)
        self.calls = 0

    def fetch(self, query, index, out_dir: Path, width, height) -> MediaResult:
        self.calls += 1
        outcome = self._outcomes.pop(0) if self._outcomes else "ok"
        if isinstance(outcome, ProviderError):
            raise outcome
        return MediaResult(
            path=out_dir / f"{self.name}_{self.calls}.bin",
            kind="video",
            provenance=Provenance(source=self.name, license="t"),
        )


def test_media_retries_a_retryable_failure_before_falling_back(tmp_path):
    from video_studio.providers.budget import FallbackMediaProvider

    primary = _Media("fal", [ProviderError("rate limited", retryable=True), "ok"])
    secondary = _Media("pexels", [])
    result = FallbackMediaProvider(primary, secondary).fetch("rain", 1, tmp_path, 1080, 1920)
    assert primary.calls == 2 and secondary.calls == 0
    assert result.provenance.source == "fal"


def test_media_falls_to_the_next_real_provider_after_the_retry(tmp_path):
    from video_studio.providers.budget import FallbackMediaProvider

    down = ProviderError("outage", retryable=True)
    primary = _Media("fal", [down, down])
    secondary = _Media("pexels", [])
    result = FallbackMediaProvider(primary, secondary).fetch("rain", 1, tmp_path, 1080, 1920)
    assert primary.calls == 2
    assert secondary.calls == 1
    assert result.provenance.source == "pexels"


def test_media_does_not_retry_a_permanent_failure(tmp_path):
    from video_studio.providers.budget import FallbackMediaProvider

    primary = _Media("fal", [ProviderError("bad request", retryable=False)])
    secondary = _Media("pexels", [])
    FallbackMediaProvider(primary, secondary).fetch("rain", 1, tmp_path, 1080, 1920)
    assert primary.calls == 1 and secondary.calls == 1


def test_ai_footage_chain_never_ends_in_the_plain_backgrounds(bare):
    from video_studio.pipeline import build_providers

    settings = bare(media_provider="replicate", replicate_api_token="r", replicate_video_scenes=0, fish_api_key="fk")
    media = build_providers(settings).media
    assert "procedural" not in media.name


def test_ai_footage_falls_back_to_stock_before_the_plain_backgrounds(bare):
    from video_studio.pipeline import build_providers

    settings = bare(
        media_provider="replicate",
        replicate_api_token="r",
        replicate_video_scenes=0,
        pixabay_api_key="x",
        pexels_api_key="p",
        fish_api_key="fk",
    )
    media = build_providers(settings).media
    assert "replicate" in media.name and "pixabay" in media.name and "procedural" not in media.name


class _Narrator:
    def __init__(self, name: str, fail: ProviderError | None) -> None:
        self.name = name
        self.voice = name + "-voice"
        self.fail = fail
        self.calls = 0

    def synthesize(self, text: str, out_path: Path) -> Path:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        out_path.write_bytes(b"RIFF")
        return out_path


def test_narration_retries_then_falls_back_to_the_other_real_voice(tmp_path):
    from video_studio.providers.budget import FallbackTTSProvider

    fish = _Narrator("fish_audio", ProviderError("429", retryable=True))
    kokoro = _Narrator("kokoro", None)
    tts = FallbackTTSProvider(fish, kokoro)
    tts.synthesize("hello", tmp_path / "a.wav")
    assert fish.calls == 2 and kokoro.calls == 1
    assert tts.name == "kokoro"
    assert tts.voice == "kokoro-voice"


def test_narration_permanent_failure_skips_the_retry(tmp_path):
    from video_studio.providers.budget import FallbackTTSProvider

    fish = _Narrator("fish_audio", ProviderError("no key", retryable=False))
    kokoro = _Narrator("kokoro", None)
    FallbackTTSProvider(fish, kokoro).synthesize("hello", tmp_path / "a.wav")
    assert fish.calls == 1 and kokoro.calls == 1


def test_narration_with_no_working_voice_raises_the_last_error(tmp_path):
    from video_studio.providers.budget import FallbackTTSProvider

    fish = _Narrator("fish_audio", ProviderError("down", retryable=True))
    kokoro = _Narrator("kokoro", ProviderError("kokoro crashed", retryable=False))
    with pytest.raises(ProviderError, match="kokoro crashed"):
        FallbackTTSProvider(fish, kokoro).synthesize("hello", tmp_path / "a.wav")


def test_fish_narration_backs_up_to_deepgram_never_kokoro(bare, voice_files):
    from video_studio.pipeline import build_providers

    settings = bare(fish_api_key="fk", deepgram_api_key="dg", pexels_api_key="p", **voice_files)
    tts = build_providers(settings).tts
    assert tts.name == "fish_audio"
    assert tts.backup is not None and tts.backup.name == "deepgram"


def test_fish_narration_without_a_deepgram_key_has_no_backup_and_no_kokoro(bare, voice_files):
    from video_studio.pipeline import build_providers

    settings = bare(fish_api_key="fk", pexels_api_key="p", **voice_files)
    tts = build_providers(settings).tts
    assert tts.name == "fish_audio" and tts.backup is None


def test_explicit_kokoro_keeps_fish_as_its_backup(bare, voice_files):
    from video_studio.pipeline import build_providers

    settings = bare(tts_provider="kokoro", fish_api_key="fk", pexels_api_key="p", **voice_files)
    tts = build_providers(settings).tts
    assert type(tts).__name__ == "FallbackTTSProvider"
    assert tts._backup.name == "fish_audio"


def test_deepgram_alone_narrates_and_has_no_kokoro_backup(bare):
    from video_studio.pipeline import build_providers

    tts = build_providers(bare(deepgram_api_key="dg", pexels_api_key="p")).tts
    assert tts.name == "deepgram"


def test_director_gets_no_plain_backgrounds_as_a_fallback(bare):
    from video_studio.pipeline import build_director

    deps = build_director(bare(openrouter_api_key="or", pexels_api_key="p"), None)
    assert deps.fallback_media is None


# ---------------------------------------------------------------- doctor: fails on the robot voice or blank backgrounds


def _checks(settings):
    from video_studio.menu.logic import service_checks

    return {c.name: c for c in service_checks(settings)}


def test_doctor_fails_when_nothing_real_is_configured(bare):
    checks = _checks(bare())
    assert checks["voice used"].ok is False
    assert checks["footage used"].ok is False
    assert checks["script used"].ok is True


def test_doctor_fails_the_robot_voice_even_when_chosen(bare):
    assert _checks(bare(tts_provider="espeak", pexels_api_key="p"))["voice used"].ok is False


def test_doctor_fails_blank_backgrounds_even_when_chosen(bare, voice_files):
    assert _checks(bare(media_provider="procedural", **voice_files))["footage used"].ok is False


def test_doctor_passes_real_voice_and_footage_and_names_them(bare, voice_files):
    checks = _checks(bare(fish_api_key="fk", pexels_api_key="p"))
    assert checks["voice used"].ok and "fish" in checks["voice used"].detail.lower()
    assert checks["footage used"].ok and "pexels" in checks["footage used"].detail.lower()
    kokoro = _checks(bare(tts_provider="kokoro", **voice_files, pexels_api_key="p"))
    assert kokoro["voice used"].ok and "kokoro" in kokoro["voice used"].detail.lower()


def test_doctor_names_deepgram_as_the_voice_when_it_is_the_only_voice_key(bare):
    voice = _checks(bare(deepgram_api_key="dg", pexels_api_key="p"))["voice used"]
    assert voice.ok and "deepgram" in voice.detail.lower() and "chosen from your keys" in voice.detail


def test_doctor_fails_the_automatic_voice_with_the_plain_sentence(bare, voice_files):
    voice = _checks(bare(pexels_api_key="p", **voice_files))["voice used"]
    assert voice.ok is False
    assert "Fish Audio" in voice.detail and "Deepgram" in voice.detail
    assert "espeak" not in voice.detail.lower() and "kokoro" not in voice.detail.lower()


def test_doctor_names_the_script_writer(bare):
    assert "openrouter" in _checks(bare(openrouter_api_key="or"))["script used"].detail.lower()


def _doctor_env(monkeypatch, tmp_path, *, real: bool):
    """A clean environment for `video-studio doctor`. `real` adds a voice key and a footage key."""
    from video_studio.menu import logic

    for name in [k for k in os.environ if k.startswith("VS_")]:
        monkeypatch.delenv(name, raising=False)
    if real:
        monkeypatch.setenv("VS_FISH_API_KEY", "fk")
        monkeypatch.setenv("VS_PEXELS_API_KEY", "p")
    get_settings.cache_clear()
    monkeypatch.setattr(logic.shutil, "which", lambda t: f"/bin/{t}")


@pytest.fixture
def _restore_settings():
    yield
    get_settings.cache_clear()


def test_doctor_cli_fails_on_robot_voice(monkeypatch, tmp_path, console, use_client, _restore_settings):  # noqa: F811
    _doctor_env(monkeypatch, tmp_path, real=False)
    use_client(_doctor_client())
    assert cli.main(["doctor"]) == 1
    out = _out(console)
    assert "FAIL" in out and "voice used" in out and "footage used" in out


def test_doctor_cli_passes_real_services(monkeypatch, tmp_path, console, use_client, _restore_settings):  # noqa: F811
    _doctor_env(monkeypatch, tmp_path, real=True)
    use_client(_doctor_client())
    assert cli.main(["doctor"]) == 0
    assert "FAIL" not in _out(console)


# ---------------------------------------------------------------- defaults in the shipped templates and docs


def test_env_example_leaves_the_provider_settings_on_auto():
    text = (ROOT / ".env.example").read_text()
    for name in ("VS_SCRIPT_PROVIDER", "VS_MEDIA_PROVIDER", "VS_TTS_PROVIDER"):
        active = [line for line in text.splitlines() if line.startswith(f"{name}=")]
        assert active == [], f"{name} is set in .env.example; an active line overrides the automatic choice"
        assert f"# {name}=auto" in text, f"{name}=auto is not documented in .env.example"


def test_setup_doc_names_each_key_and_the_refusal_sentence():
    setup = (ROOT / "docs" / "SETUP.md").read_text()
    assert NO_VOICE_OR_FOOTAGE in setup
    for key in (
        "VS_OPENROUTER_API_KEY",
        "VS_PEXELS_API_KEY",
        "VS_PIXABAY_API_KEY",
        "VS_FISH_API_KEY",
        "VS_DEEPGRAM_API_KEY",
    ):
        assert key in setup


# DEC-0003 (Connor, 2026-11-10): voice Fish Audio then Deepgram; footage AI images first, stock as fallback.
DEC_0003_PHRASES = ("Fish Audio, then Deepgram", "AI images first", "Replicate, then fal", "Pixabay, then Pexels")


@pytest.mark.parametrize("doc", ["README.md", "docs/SETUP.md", ".env.example"])
def test_docs_state_the_dec_0003_order(doc):
    text = (ROOT / doc).read_text()
    for phrase in DEC_0003_PHRASES:
        assert phrase in text, f"{doc} does not state the DEC-0003 order: missing {phrase!r}"


def test_narration_doc_states_the_voice_order():
    text = (ROOT / "docs" / "NARRATION.md").read_text()
    assert "Fish Audio, then Deepgram" in text
    assert "never espeak or kokoro" in text.lower()


def test_readme_describes_the_automatic_choice():
    readme = (ROOT / "README.md").read_text()
    assert "auto" in readme.lower() and "docs/SETUP.md" in readme
    assert "VS_TTS_PROVIDER=espeak`" not in readme
