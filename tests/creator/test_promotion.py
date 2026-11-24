from types import SimpleNamespace

import pytest

from video_studio.creator.promotion import promotion_cta, set_promotion


def target(provider="youtube", *, name="channel", integration_id="account", formats=("short", "long")):
    return SimpleNamespace(name=name, integration_id=integration_id, provider=provider, formats=formats)


def asset(kind="short"):
    return {"kind": kind, "sha256": "a" * 64, "description": "Long copy", "short_content": "Short copy"}


def approve(source, destination, route="profile", rights="owned"):
    return set_promotion(source, destination, route=route, rights=rights, destination_confirmed=True)


@pytest.mark.parametrize("provider", ["youtube", "tiktok", "instagram", "linkedin", "x"])
def test_default_is_unbranded_and_profile_approval_is_target_specific(provider):
    original = asset()
    destination = target(provider)
    assert promotion_cta(original, destination) is None
    revised = approve(original, destination)
    assert "profile links" in promotion_cta(revised, destination)
    assert "https://" not in promotion_cta(revised, destination)
    assert promotion_cta(revised, target(provider, name="other")) is None
    assert original == asset()
    assert revised["description"] == original["description"]
    assert revised["short_content"] == original["short_content"]
    assert set_promotion(revised, destination, route="off") == original


@pytest.mark.parametrize("rights,confirmed", [(None, True), ("licensed", True), ("owned", False), ("owned", 1)])
def test_explicit_rights_and_route_confirmation_are_required(rights, confirmed):
    with pytest.raises(ValueError, match="Confirm promotional rights"):
        set_promotion(asset(), target(), route="profile", rights=rights, destination_confirmed=confirmed)


def test_youtube_short_related_demo_never_adds_external_url():
    destination = target()
    revised = approve(asset(), destination, "related-demo", "licensed-with-promotion")
    assert "related video" in promotion_cta(revised, destination)
    assert "https://" not in promotion_cta(revised, destination)
    with pytest.raises(ValueError, match="not supported"):
        approve(asset(), destination, "site")


@pytest.mark.parametrize("provider,kind", [("youtube", "long"), ("facebook", "long"), ("linkedin", "short")])
def test_site_route_only_where_supported(provider, kind):
    destination = target(provider)
    assert promotion_cta(approve(asset(kind), destination, "site"), destination).endswith("https://aividio.com")


@pytest.mark.parametrize(
    "provider,kind,route",
    [("tiktok", "short", "site"), ("youtube", "long", "related-demo"), ("instagram", "short", "related-demo")],
)
def test_unsupported_routes_are_rejected(provider, kind, route):
    with pytest.raises(ValueError, match="not supported"):
        approve(asset(kind), target(provider), route)


def test_changed_media_destination_or_format_invalidates_approval():
    destination = target()
    revised = approve(asset(), destination)
    for edited, routed in (
        ({**revised, "sha256": "b" * 64}, destination),
        (revised, target(integration_id="replacement")),
        (revised, target("tiktok")),
        ({**revised, "kind": "long"}, destination),
    ):
        with pytest.raises(ValueError, match="no longer matches"):
            promotion_cta(edited, routed)


def test_revocation_preserves_other_approved_targets():
    first, second = target(), target("instagram", name="other")
    revised = approve(approve(asset(), first), second)
    cleared = set_promotion(revised, first, route="off")
    assert promotion_cta(cleared, first) is None
    assert promotion_cta(cleared, second) is not None
    assert promotion_cta(revised, first) is not None


def test_bad_persisted_approval_fails_closed():
    destination = target()
    for bad in (None, [], {"channel": None}, {"channel": {"rights": "owned", "route": "profile"}}):
        with pytest.raises(ValueError):
            promotion_cta({**asset(), "promotion": bad}, destination)
    with pytest.raises(ValueError, match="not routed"):
        approve(asset(), target(formats=("long",)))
