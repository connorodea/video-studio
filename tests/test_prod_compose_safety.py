"""TDD proving tests for production compose VS_ENV enforcement (security.gaps[4] / blockers[4])."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from video_studio.config import Settings, production_problems

ROOT = Path(__file__).resolve().parents[1]
PROD_COMPOSE = ROOT / "deploy" / "server" / "compose.prod.yaml"


def _load_prod_compose() -> dict:
    data = yaml.safe_load(PROD_COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_prod_compose_sets_vs_env_production_on_app_template_and_all_app_services():
    compose = _load_prod_compose()
    app_env = compose["x-app"]["environment"]
    assert app_env.get("VS_ENV") == "production"
    for service_name in ("migrate", "api", "worker"):
        service_env = compose["services"][service_name]["environment"]
        assert service_env.get("VS_ENV") == "production", f"{service_name} missing VS_ENV=production"


def test_prod_compose_vs_env_triggers_production_guardrails_and_sentry_env(monkeypatch):
    for var in ("VS_SIGNING_SECRET", "VS_PUBLIC_BASE_URL", "VS_METRICS_TOKEN", "VS_SENTRY_ENVIRONMENT"):
        monkeypatch.delenv(var, raising=False)
    compose = _load_prod_compose()
    vs_env = compose["services"]["api"]["environment"].get("VS_ENV", "development")

    with pytest.raises(ValidationError, match="VS_ENV=production refuses to start") as exc_info:
        Settings(_env_file=None, vs_env=vs_env)
    msg = str(exc_info.value)
    assert "VS_SIGNING_SECRET" in msg
    assert "VS_PUBLIC_BASE_URL" in msg
    assert "VS_METRICS_TOKEN" in msg

    safe = Settings(
        _env_file=None,
        vs_env=vs_env,
        signing_secret="s" * 32,
        public_base_url="https://studio.example.com",
        metrics_token="m" * 24,
    )
    assert safe.vs_env == "production"
    assert production_problems(safe) == []
    assert safe.sentry_environment == "production"
