"""`.env.example` lists every Settings field, and `.env.production.example` lists the server-only secrets (UPS-694).

A new field added to Settings without a line in `.env.example` fails here, so the template cannot drift behind the
code. Every line in both templates is a commented or blank placeholder for a secret; no real value belongs in them.
"""

import re
from pathlib import Path

import pytest

from video_studio.config import Settings

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / ".env.example"
PRODUCTION = ROOT / ".env.production.example"

# Names that must be set on the production server. Each is marked "[prod]" in .env.example.
PRODUCTION_SETTINGS = (
    "database_url",
    "redis_url",
    "signing_secret",
    "public_base_url",
    "metrics_token",
    "stripe_secret_key",
    "stripe_webhook_secret",
)

# Server-only variables with no VS_ prefix (read by compose and the monitoring scripts, never by Settings).
PRODUCTION_SECRETS = (
    "POSTGRES_PASSWORD",
    "VS_REDIS_PASSWORD",
    "RESEND_API_KEY",
    "VS_ALERT_EMAIL_TO",
    "VS_HEARTBEAT_URL",
    "VS_HEARTBEAT_TOKEN",
)

ASSIGNMENT = re.compile(r"^\s*#?\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$", re.M)


def _documented_names(text: str) -> set[str]:
    """Variable names that appear as an assignment, commented or not."""
    return {m.group(1) for m in ASSIGNMENT.finditer(text) if m.group(1).startswith("VS_")}


def test_every_settings_field_is_listed_in_env_example():
    documented = _documented_names(EXAMPLE.read_text())
    missing = sorted(f"VS_{name.upper()}" for name in Settings.model_fields if f"VS_{name.upper()}" not in documented)
    assert missing == [], f"Settings fields missing from .env.example: {missing}"


def test_env_example_lists_no_variable_that_settings_does_not_read():
    # Catches a typo or a removed field: a template line that does nothing.
    known = {f"VS_{name.upper()}" for name in Settings.model_fields}
    extra = sorted(name for name in _documented_names(EXAMPLE.read_text()) if name not in known)
    # VS_ variables read outside Settings (compose, scripts, the web UI) are allowed; they are listed here on purpose.
    allowed_outside_settings = {"VS_EFFECTS_HOST_DIR", "VS_ALERT_EMAIL_FROM", "VS_REDIS_PASSWORD"}
    assert [n for n in extra if n not in allowed_outside_settings] == []


@pytest.mark.parametrize("field", PRODUCTION_SETTINGS)
def test_production_settings_are_marked_prod(field):
    lines = EXAMPLE.read_text().splitlines()
    name = f"VS_{field.upper()}"
    index = next((i for i, line in enumerate(lines) if re.match(rf"^\s*#?\s*{name}\s*=", line)), None)
    assert index is not None, f"{name} is not in .env.example"
    assert "[prod]" in lines[index - 1] or "[prod]" in lines[index], f"{name} is not marked [prod] in .env.example"


def test_production_template_exists_and_lists_every_server_secret():
    assert PRODUCTION.exists(), ".env.production.example is missing"
    names = {m.group(1) for m in ASSIGNMENT.finditer(PRODUCTION.read_text())}
    missing = sorted(set(PRODUCTION_SECRETS) - names)
    assert missing == [], f"server-only variables missing from .env.production.example: {missing}"


def test_production_template_marks_each_secret_required_and_holds_no_value():
    lines = PRODUCTION.read_text().splitlines()
    for secret in PRODUCTION_SECRETS:
        index = next(i for i, line in enumerate(lines) if re.match(rf"^{secret}\s*=", line))
        assert "required" in lines[index - 1].lower(), f"{secret} is not marked required"
        value = lines[index].split("=", 1)[1].strip()
        assert value == "", f"{secret} carries a value in .env.production.example"
