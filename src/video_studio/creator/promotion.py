"""Explicit per-asset, per-destination permission for AIVIDIO promotional captions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from video_studio.creator.config import Target

_RIGHTS = ("owned", "licensed-with-promotion")
_SITE = "Made with AIVIDIO. Try it at https://aividio.com"
_PROFILE = "Made with AIVIDIO. Find AIVIDIO in this account's profile links."
_RELATED = "Made with AIVIDIO. Open the related video for a product demo."


def _cta(route: str, provider: str, kind: str) -> str:
    if route == "profile":
        return _PROFILE
    if route == "related-demo" and provider == "youtube" and kind == "short":
        return _RELATED
    if route == "site" and (
        provider in ("linkedin", "linkedin-page") or (provider in ("youtube", "facebook") and kind == "long")
    ):
        return _SITE
    raise ValueError("Promotion route is not supported for this destination and format; choose a confirmed profile link.")


def _identity(asset: dict, target: Target) -> dict:
    kind = asset.get("kind")
    digest = asset.get("sha256")
    if kind not in target.formats:
        raise ValueError("The asset format is not routed to this destination.")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Promotion requires a prepared media checksum.")
    return {"integration_id": target.integration_id, "provider": target.provider, "kind": kind, "media_sha256": digest}


def _approvals(asset: dict) -> dict:
    approvals = asset.get("promotion", {})
    if not isinstance(approvals, dict):
        raise ValueError("Promotion approvals must be a per-target object.")
    return approvals


def set_promotion(
    asset: dict, target: Target, *, route: str, rights: str | None = None, destination_confirmed: bool = False
) -> dict:
    """Return an edited manifest asset. Never change original captions, media or receipts."""
    approvals = dict(_approvals(asset))
    if route == "off":
        approvals.pop(target.name, None)
    else:
        if rights not in _RIGHTS or destination_confirmed is not True:
            raise ValueError("Confirm promotional rights and the actual destination route before opting in.")
        identity = _identity(asset, target)
        _cta(route, target.provider, identity["kind"])
        approvals[target.name] = {
            **identity,
            "rights": rights,
            "route": route,
            "destination_confirmed": True,
        }
    revised = dict(asset)
    if approvals:
        revised["promotion"] = approvals
    else:
        revised.pop("promotion", None)
    return revised


def promotion_cta(asset: dict, target: Target) -> str | None:
    """Revalidate persisted approval on every payload preview or submission."""
    approvals = _approvals(asset)
    if target.name not in approvals:
        return None
    approval = approvals[target.name]
    if not isinstance(approval, dict):
        raise ValueError("Invalid promotion approval; clear it and review the destination again.")
    identity = _identity(asset, target)
    if (
        any(approval.get(key) != value for key, value in identity.items())
        or approval.get("rights") not in _RIGHTS
        or approval.get("destination_confirmed") is not True
    ):
        raise ValueError("Promotion approval no longer matches the media or destination; review it again.")
    return _cta(approval.get("route"), target.provider, identity["kind"])
