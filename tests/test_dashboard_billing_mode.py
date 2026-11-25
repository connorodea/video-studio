import pytest

from video_studio.billing import dashboard_billing_mode


@pytest.mark.parametrize(
    ("key", "webhook", "expected"),
    [
        ("", "", "disabled"),
        ("sk_test_dummy", "", "disabled"),
        ("", "whsec_dummy", "disabled"),
        ("sk_test_dummy", "whsec_dummy", "test"),
        ("rk_test_dummy", "whsec_dummy", "test"),
        ("sk_live_dummy", "whsec_dummy", "held"),
        ("rk_live_dummy", "whsec_dummy", "held"),
        ("unknown", "whsec_dummy", "held"),
        ("sk_test_dummy", "  ", "disabled"),
    ],
)
def test_dashboard_billing_mode(key, webhook, expected):
    assert dashboard_billing_mode(key, webhook) == expected
