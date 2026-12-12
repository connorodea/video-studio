"""Whop billing webhook (`POST /v1/billing/whop/webhook`) and "Sign in with Whop" OAuth routes (`/v1/auth/whop/*`)."""

import logging
import secrets
import uuid
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from video_studio.api import MAX_ACTIVE_KEYS, DbSession, _active_keys, _lock_tenant
from video_studio.auth import create_user_session, normalize_email, set_session_cookie
from video_studio.auth_api import _auth_payload, _enforce_auth_rate_limit
from video_studio.config import Settings, get_settings
from video_studio.db import (
    OAuthState,
    Tenant,
    User,
    WhopEvent,
    WhopMembership,
    create_api_key,
    hash_key,
    session_scope,
    utcnow,
)
from video_studio.observability import audit
from video_studio.whop import (
    VerifiedWhopWebhook,
    WhopError,
    WhopOAuthClient,
    generate_pkce_pair,
    parse_whop_transition,
    verify_id_token_nonce,
    verify_whop_webhook,
)

log = logging.getLogger(__name__)
router = APIRouter()

OAUTH_STATE_TTL_S = 600
_OAUTH_PASSWORD_SENTINEL = "!oauth-whop-unusable-password"


def _whop_oauth_client(settings: Settings) -> WhopOAuthClient:
    if not settings.whop_client_id.strip():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Whop OAuth is not configured")
    return WhopOAuthClient(
        client_id=settings.whop_client_id,
        client_secret=settings.whop_client_secret,
        oauth_base=settings.whop_oauth_base,
        account_id=settings.whop_account_id,
    )


def _whop_redirect_uri(settings: Settings) -> str:
    if settings.whop_redirect_uri.strip():
        return settings.whop_redirect_uri.strip()
    return f"{settings.web_origin}/api/auth/whop/callback"


def _safe_next_path(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned.startswith("/") or cleaned.startswith("//") or "\\" in cleaned or len(cleaned) > 512:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "next must be a relative path starting with /")
    return cleaned


def _record_whop_event_once(db: Session, webhook_id: str) -> bool:
    """Atomically insert `webhook_id` into `whop_events`. Returns False if already processed."""
    dialect = db.bind.dialect.name if db.bind is not None else "postgresql"
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    first = db.execute(
        dialect_insert(WhopEvent)
        .values(id=webhook_id, received_at=utcnow())
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(WhopEvent.id)
    ).scalar_one_or_none()
    return first is not None


def _select_tenant_locked(db: Session, stmt):
    dialect = db.bind.dialect.name if db.bind is not None else "postgresql"
    if dialect != "sqlite":
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def _apply_whop_event(verified: VerifiedWhopWebhook) -> dict:
    """Apply one verified Whop webhook event idempotently with out-of-order and cross-tenant guards."""
    settings = get_settings()
    skipped = {"received": True, "applied": False}
    transition = parse_whop_transition(verified, settings=settings)

    with session_scope() as db:
        if not _record_whop_event_once(db, verified.webhook_id):
            return skipped

        if transition is None:
            return skipped

        expected_account = settings.whop_account_id.strip()
        if expected_account and transition.account_id and transition.account_id != expected_account:
            log.warning("whop webhook ignored: account_id mismatch")
            return skipped

        tenant: Tenant | None = None
        if transition.tenant_id:
            try:
                tid = uuid.UUID(transition.tenant_id)
            except ValueError:
                return skipped
            tenant = _select_tenant_locked(db, select(Tenant).where(Tenant.id == tid))
            if tenant is None:
                return skipped
            if tenant.whop_user_id and transition.whop_user_id and tenant.whop_user_id != transition.whop_user_id:
                return skipped
        elif transition.membership_id:
            tenant = _select_tenant_locked(
                db, select(Tenant).where(Tenant.whop_membership_id == transition.membership_id)
            )
            if tenant is not None and tenant.whop_user_id and transition.whop_user_id:
                if tenant.whop_user_id != transition.whop_user_id:
                    return skipped

        if tenant is None and transition.whop_user_id:
            tenant = _select_tenant_locked(db, select(Tenant).where(Tenant.whop_user_id == transition.whop_user_id))

        if tenant is None:
            if not (transition.allow_provision_tenant and transition.whop_user_id):
                return skipped
            workspace_name = (transition.display_name or f"Whop {transition.whop_user_id}")[:200]
            tenant = Tenant(
                name=workspace_name,
                plan=transition.target_plan or "pro",
                billing_status=transition.target_billing_status,
                whop_user_id=transition.whop_user_id,
                whop_membership_id=transition.membership_id,
                whop_membership_event_ts=transition.event_ts,
            )
            db.add(tenant)
            db.flush()
            if transition.membership_id:
                db.add(
                    WhopMembership(
                        tenant_id=tenant.id,
                        id=transition.membership_id,
                        last_event_ts=transition.event_ts,
                        terminal=transition.terminal,
                    )
                )
            audit(
                "billing.whop_provisioned",
                tenant=str(tenant.id),
                whop_event=transition.event_type,
                status=tenant.billing_status,
                plan=tenant.plan,
            )
            return {
                "received": True,
                "applied": True,
                "status": tenant.billing_status,
                "plan": tenant.plan,
            }

        # Existing tenant: enforce per-membership and per-tenant ordering + terminal cancellation guards.
        mem_id = transition.membership_id
        current_mem_id = tenant.whop_membership_id

        if mem_id:
            mem_row = db.get(WhopMembership, (tenant.id, mem_id))
            if mem_row is not None:
                if mem_row.terminal and not transition.terminal:
                    return skipped
                if transition.event_ts < mem_row.last_event_ts:
                    return skipped

            def _record_mem() -> None:
                if mem_row is None:
                    db.add(
                        WhopMembership(
                            tenant_id=tenant.id,
                            id=mem_id,
                            last_event_ts=transition.event_ts,
                            terminal=transition.terminal,
                        )
                    )
                else:
                    mem_row.last_event_ts = max(mem_row.last_event_ts, transition.event_ts)
                    mem_row.terminal = mem_row.terminal or transition.terminal

            if current_mem_id is not None and current_mem_id != mem_id:
                if transition.target_billing_status != "active":
                    # Record cancellation/failure on foreign membership without disturbing the tenant's active one.
                    _record_mem()
                    return skipped
                if tenant.whop_membership_event_ts is not None and transition.event_ts < tenant.whop_membership_event_ts:
                    return skipped

            _record_mem()
            tenant.whop_membership_id = mem_id
        else:
            # Event without a membership_id (e.g. payment.failed / refund keyed by whop_user_id).
            if tenant.whop_membership_event_ts is not None and transition.event_ts < tenant.whop_membership_event_ts:
                return skipped
            if current_mem_id is not None:
                cur_row = db.get(WhopMembership, (tenant.id, current_mem_id))
                if cur_row is not None and cur_row.terminal and not transition.terminal:
                    return skipped
                if cur_row is not None and transition.terminal:
                    cur_row.terminal = True
                    cur_row.last_event_ts = max(cur_row.last_event_ts, transition.event_ts)
                elif cur_row is None and transition.terminal:
                    db.add(
                        WhopMembership(
                            tenant_id=tenant.id,
                            id=current_mem_id,
                            last_event_ts=transition.event_ts,
                            terminal=True,
                        )
                    )

        if transition.whop_user_id and not tenant.whop_user_id:
            other = db.execute(select(Tenant.id).where(Tenant.whop_user_id == transition.whop_user_id)).scalar_one_or_none()
            if other is not None and other != tenant.id:
                return skipped
            tenant.whop_user_id = transition.whop_user_id

        tenant.whop_membership_event_ts = max(tenant.whop_membership_event_ts or 0, transition.event_ts)
        tenant.billing_status = transition.target_billing_status
        if transition.target_plan is not None:
            tenant.plan = transition.target_plan
        elif transition.target_billing_status == "active" and tenant.plan == "free":
            tenant.plan = "pro"

        final_status = tenant.billing_status
        final_plan = tenant.plan
        tid_str = str(tenant.id)

    audit(
        "billing.whop_event_applied",
        tenant=tid_str,
        whop_event=transition.event_type,
        status=final_status,
        plan=final_plan,
    )
    return {"received": True, "applied": True, "status": final_status, "plan": final_plan}


@router.post("/v1/billing/whop/webhook")
async def whop_billing_webhook(request: Request) -> dict:
    """Whop Standard Webhooks receiver: signature-verified, idempotent entitlement transitions."""
    settings = get_settings()
    secret = settings.whop_webhook_secret
    if not secret.strip():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Whop billing is not configured")
    payload = await request.body()
    try:
        verified = verify_whop_webhook(payload, request.headers, secret)
    except WhopError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return await run_in_threadpool(_apply_whop_event, verified)


def _consume_oauth_state(db: Session, raw_state: str, provider: str = "whop") -> OAuthState | None:
    if not raw_state:
        return None
    now = utcnow()
    cmp_now = now.replace(tzinfo=None) if db.bind is not None and db.bind.dialect.name == "sqlite" else now
    state_hash = db.execute(
        update(OAuthState)
        .where(
            OAuthState.state_hash == hash_key(raw_state),
            OAuthState.provider == provider,
            OAuthState.consumed_at.is_(None),
            OAuthState.expires_at > cmp_now,
        )
        .values(consumed_at=now)
        .returning(OAuthState.state_hash)
    ).scalar_one_or_none()
    if state_hash is None:
        return None
    return db.get(OAuthState, state_hash)


@router.get("/v1/auth/whop/start")
def whop_auth_start(
    request: Request,
    db: DbSession,
    redirect: bool = Query(default=False),
    next: str | None = Query(default=None),
    mint_api_key: bool = Query(default=False),
) -> Response:
    """Initiate "Sign in with Whop" OAuth 2.1 + PKCE flow; returns authorize URL (or 302 with ?redirect=true)."""
    _enforce_auth_rate_limit(request, "login")
    settings = get_settings()
    oauth = _whop_oauth_client(settings)
    redirect_after = _safe_next_path(next)

    raw_state = secrets.token_urlsafe(32)
    verifier, challenge = generate_pkce_pair()
    nonce = secrets.token_urlsafe(24)
    now = utcnow()
    db.add(
        OAuthState(
            state_hash=hash_key(raw_state),
            provider="whop",
            code_verifier=verifier,
            nonce=nonce,
            redirect_after=redirect_after,
            mint_api_key=mint_api_key,
            created_at=now,
            expires_at=now + timedelta(seconds=OAUTH_STATE_TTL_S),
        )
    )
    db.commit()

    authorize_url = oauth.build_authorize_url(
        redirect_uri=_whop_redirect_uri(settings),
        state=raw_state,
        code_challenge=challenge,
        nonce=nonce,
    )
    if redirect:
        return RedirectResponse(url=authorize_url, status_code=status.HTTP_302_FOUND)
    return JSONResponse({"url": authorize_url, "state": raw_state, "expires_in": OAUTH_STATE_TTL_S})


@router.get("/v1/auth/whop/callback")
def whop_auth_callback(
    request: Request,
    db: DbSession,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
    format: str | None = Query(default=None),
) -> Response:
    """Complete "Sign in with Whop" OAuth callback, create/link user+tenant, and issue `vs_session` cookie."""
    _enforce_auth_rate_limit(request, "login")
    if error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Whop sign-in denied: {error}")
    if not code or not state:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "missing OAuth code or state")

    settings = get_settings()
    oauth = _whop_oauth_client(settings)

    oauth_state = _consume_oauth_state(db, state, provider="whop")
    if oauth_state is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid or expired OAuth state")
    # Persist consumption immediately so a downstream token-exchange failure cannot allow state replay.
    db.commit()

    try:
        tokens = oauth.exchange_code(
            code=code,
            redirect_uri=_whop_redirect_uri(settings),
            code_verifier=oauth_state.code_verifier,
        )
        id_token = tokens.get("id_token")
        if isinstance(id_token, str) and id_token:
            verify_id_token_nonce(id_token, oauth_state.nonce)
        userinfo = oauth.fetch_userinfo(str(tokens["access_token"]))
    except WhopError as exc:
        raise HTTPException(exc.status, str(exc)) from exc

    whop_user_id = str(userinfo.get("sub") or userinfo.get("id") or "").strip()
    if not whop_user_id or len(whop_user_id) > 64:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Whop userinfo did not return a user identifier")

    raw_email = userinfo.get("email")
    email: str | None = None
    if isinstance(raw_email, str) and raw_email.strip():
        try:
            email = normalize_email(raw_email)
        except ValueError:
            email = None
    email_verified_flag = userinfo.get("email_verified")
    email_verified = email_verified_flag is not False and email is not None
    display_name = (
        str(userinfo.get("name") or userinfo.get("preferred_username") or userinfo.get("username") or "").strip()
        or (email.split("@", 1)[0] if email else whop_user_id)
    )[:200]

    user = db.execute(select(User).where(User.whop_user_id == whop_user_id)).scalar_one_or_none()
    tenant: Tenant | None = None

    if user is not None:
        tenant = db.get(Tenant, user.tenant_id)
        if tenant is None:
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "account workspace missing")
        if not tenant.whop_user_id:
            tenant.whop_user_id = whop_user_id
    else:
        if email is not None:
            existing_email_user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
            if existing_email_user is not None:
                if not email_verified:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        "cannot link unverified Whop email to an existing account",
                    )
                if existing_email_user.whop_user_id and existing_email_user.whop_user_id != whop_user_id:
                    raise HTTPException(status.HTTP_409_CONFLICT, "account is already linked to another Whop user")
                existing_tenant = db.get(Tenant, existing_email_user.tenant_id)
                if existing_tenant is None:
                    raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "account workspace missing")
                if existing_tenant.whop_user_id and existing_tenant.whop_user_id != whop_user_id:
                    raise HTTPException(status.HTTP_409_CONFLICT, "workspace is already linked to another Whop user")
                existing_email_user.whop_user_id = whop_user_id
                if existing_email_user.email_verified_at is None:
                    existing_email_user.email_verified_at = utcnow()
                if not existing_tenant.whop_user_id:
                    existing_tenant.whop_user_id = whop_user_id
                user = existing_email_user
                tenant = existing_tenant

        if user is None:
            # If a signed Whop purchase webhook already provisioned a tenant for this Whop user, attach to it.
            tenant = db.execute(select(Tenant).where(Tenant.whop_user_id == whop_user_id)).scalar_one_or_none()
            if tenant is None:
                tenant = Tenant(
                    name=display_name or "Whop Workspace",
                    plan="free",
                    billing_status="pending_payment",
                    whop_user_id=whop_user_id,
                )
                db.add(tenant)
                db.flush()
            user_email = email if email is not None else f"{whop_user_id}@whop.local"
            user = User(
                tenant_id=tenant.id,
                email=user_email,
                password_hash=_OAUTH_PASSWORD_SENTINEL,
                whop_user_id=whop_user_id,
                email_verified_at=utcnow() if email_verified else None,
            )
            db.add(user)
            try:
                db.flush()
            except IntegrityError as exc:
                db.rollback()
                raise HTTPException(status.HTTP_409_CONFLICT, "Whop account link conflict; retry sign-in") from exc

    _, raw_session = create_user_session(db, user, settings.auth_session_ttl_s)
    raw_api_key: str | None = None
    if oauth_state.mint_api_key:
        _lock_tenant(db, tenant.id)
        if _active_keys(db, tenant.id) >= MAX_ACTIVE_KEYS:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"at most {MAX_ACTIVE_KEYS} active API keys per tenant; revoke one first",
            )
        _, raw_api_key = create_api_key(db, tenant.id)

    db.commit()
    audit("auth.whop_login", tenant=str(tenant.id), user=str(user.id), minted_key=bool(raw_api_key))

    payload = _auth_payload(tenant, user, api_key=raw_api_key, auth_method="whop_oauth")
    payload["whop_user_id"] = whop_user_id
    payload["whop_membership_id"] = tenant.whop_membership_id

    accept = (request.headers.get("accept") or "").lower()
    wants_json = format == "json" or oauth_state.mint_api_key or ("application/json" in accept and "text/html" not in accept)
    if wants_json:
        resp: Response = JSONResponse(payload)
    else:
        dest_path = oauth_state.redirect_after or ("/" if tenant.billing_status == "active" else "/pricing")
        resp = RedirectResponse(url=f"{settings.web_origin}{dest_path}", status_code=status.HTTP_302_FOUND)
    set_session_cookie(resp, raw_session, settings)
    return resp
