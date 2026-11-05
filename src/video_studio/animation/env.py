"""One configuration scheme for the animated pipeline: FilmFusion's VS_ variables.

Code here asks for a setting by its old AnimationUnlimited name (AU_IMAGE_PROVIDER, REPLICATE_API_TOKEN, ...).
The VS_ name is read first; the old name still works as a fallback so existing shells and render hosts keep running.

  AU_<X>               -> VS_ANIMATION_<X>
  OPENTOONZ_<X>        -> VS_OPENTOONZ_<X>
  provider keys        -> the VS_ key the short-form pipeline already reads (one key per provider for both)
"""

from __future__ import annotations

import os

SHARED = {
    "OPENAI_API_KEY": "VS_OPENAI_API_KEY",
    "OPENROUTER_API_KEY": "VS_OPENROUTER_API_KEY",
    "REPLICATE_API_TOKEN": "VS_REPLICATE_API_TOKEN",
    "FAL_KEY": "VS_FAL_API_KEY",
    "RUNWARE_API_KEY": "VS_RUNWARE_API_KEY",
}
# Settings fields that hold the shared keys, so `video-studio animate` sees keys kept in .env like every other command.
_SETTINGS_FIELDS = {
    "VS_OPENAI_API_KEY": "openai_api_key",
    "VS_OPENROUTER_API_KEY": "openrouter_api_key",
    "VS_REPLICATE_API_TOKEN": "replicate_api_token",
    "VS_FAL_API_KEY": "fal_api_key",
    "VS_RUNWARE_API_KEY": "runware_api_key",
}


def vs_name(name: str) -> str:
    if name in SHARED:
        return SHARED[name]
    if name.startswith("AU_"):
        return "VS_ANIMATION_" + name[3:]
    if name.startswith("OPENTOONZ_"):
        return "VS_" + name
    return name


def get(name: str, default: str | None = None) -> str | None:
    """The VS_ value when set and not empty, else the old name's value, else `default`."""
    value = os.environ.get(vs_name(name))
    if value:
        return value
    value = os.environ.get(name)
    return default if value is None else value


def load_settings_keys() -> None:
    """Copy provider keys from FilmFusion's Settings (which reads .env) into the process environment when unset."""
    from video_studio.config import Settings

    settings = Settings()
    for var, field in _SETTINGS_FIELDS.items():
        value = getattr(settings, field, "")
        if value and not os.environ.get(var):
            os.environ[var] = value
