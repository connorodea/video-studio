"""Billing return URLs: localhost for development, derived from VS_PUBLIC_BASE_URL when that is set (UPS-677)."""

import pytest

from video_studio.config import Settings

DEV_SUCCESS = "http://localhost:3100/?billing=success"
DEV_CANCEL = "http://localhost:3100/?billing=cancelled"


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("VS_PUBLIC_BASE_URL", "VS_BILLING_SUCCESS_URL", "VS_BILLING_CANCEL_URL"):
        monkeypatch.delenv(name, raising=False)


def test_billing_urls_stay_on_localhost_when_no_public_base_url_is_set(clean_env):
    s = Settings(_env_file=None)
    assert s.billing_success_url == DEV_SUCCESS
    assert s.billing_cancel_url == DEV_CANCEL


def test_billing_urls_derive_from_public_base_url_from_the_environment(clean_env, monkeypatch):
    monkeypatch.setenv("VS_PUBLIC_BASE_URL", "https://aividio.com")
    s = Settings(_env_file=None)
    assert s.billing_success_url == "https://aividio.com/?billing=success"
    assert s.billing_cancel_url == "https://aividio.com/?billing=cancelled"


def test_billing_urls_derive_from_an_explicit_public_base_url_and_drop_a_trailing_slash(clean_env):
    s = Settings(_env_file=None, public_base_url="https://aividio.com/")
    assert s.billing_success_url == "https://aividio.com/?billing=success"
    assert s.billing_cancel_url == "https://aividio.com/?billing=cancelled"


def test_explicit_billing_urls_win_over_the_public_base_url(clean_env):
    s = Settings(
        _env_file=None,
        public_base_url="https://aividio.com",
        billing_success_url="https://app.example/done",
        billing_cancel_url="https://app.example/stop",
    )
    assert s.billing_success_url == "https://app.example/done"
    assert s.billing_cancel_url == "https://app.example/stop"


def test_one_explicit_billing_url_is_kept_and_the_other_is_derived(clean_env):
    s = Settings(_env_file=None, public_base_url="https://aividio.com", billing_cancel_url="https://app.example/stop")
    assert s.billing_success_url == "https://aividio.com/?billing=success"
    assert s.billing_cancel_url == "https://app.example/stop"
