"""Self-serve auth primitives: scrypt password hashing, sessions, verification/reset tokens, and email delivery."""

import base64
import hashlib
import hmac
import logging
import re
import secrets
import uuid
from datetime import timedelta

import httpx
from fastapi import Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from video_studio.config import Settings
from video_studio.db import AuthToken, User, UserSession, hash_key, utcnow

log = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "vs_session"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RESEND_URL = "https://api.resend.com/emails"


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if not email or len(email) > 320 or not _EMAIL_RE.match(email):
        raise ValueError("invalid email address")
    return email


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Hash a password with stdlib scrypt (memory-hard KDF, RFC 7914)."""
    if len(password) < 8 or len(password) > 128:
        raise ValueError("password must be between 8 and 128 characters")
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=raw_salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    s_b64 = base64.urlsafe_b64encode(raw_salt).decode("ascii")
    d_b64 = base64.urlsafe_b64encode(digest).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${s_b64}${d_b64}"


_DUMMY_HASH = hash_password("dummy-password-for-timing-equalization", salt=b"0123456789abcdef")


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    target = stored_hash or _DUMMY_HASH
    try:
        scheme, n_s, r_s, p_s, s_b64, d_b64 = target.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        salt = base64.urlsafe_b64decode(s_b64.encode("ascii"))
        expected = base64.urlsafe_b64decode(d_b64.encode("ascii"))
        derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    matched = hmac.compare_digest(derived, expected)
    return matched if stored_hash is not None else False


def create_user_session(db: Session, user: User, ttl_s: int) -> tuple[UserSession, str]:
    raw = "vss_" + secrets.token_urlsafe(32)
    now = utcnow()
    sess = UserSession(
        user_id=user.id,
        tenant_id=user.tenant_id,
        token_hash=hash_key(raw),
        created_at=now,
        expires_at=now + timedelta(seconds=ttl_s),
    )
    db.add(sess)
    db.flush()
    return sess, raw


def lookup_active_session(db: Session, raw_token: str) -> UserSession | None:
    if not raw_token:
        return None
    sess = db.execute(
        select(UserSession).where(
            UserSession.token_hash == hash_key(raw_token),
            UserSession.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if sess is None:
        return None
    expires = sess.expires_at
    now = utcnow()
    if expires.tzinfo is None:
        now = now.replace(tzinfo=None)
    if expires <= now:
        return None
    return sess


def revoke_user_session(db: Session, raw_token: str) -> bool:
    if not raw_token:
        return False
    sess = db.execute(
        select(UserSession).where(
            UserSession.token_hash == hash_key(raw_token),
            UserSession.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if sess is None:
        return False
    sess.revoked_at = utcnow()
    db.flush()
    return True


def revoke_all_user_sessions(db: Session, user_id: uuid.UUID) -> int:
    result = db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    db.flush()
    return int(result.rowcount or 0)


def create_auth_token(db: Session, user_id: uuid.UUID, purpose: str, ttl_s: int) -> tuple[AuthToken, str]:
    raw = secrets.token_urlsafe(32)
    now = utcnow()
    tok = AuthToken(
        user_id=user_id,
        purpose=purpose,
        token_hash=hash_key(raw),
        created_at=now,
        expires_at=now + timedelta(seconds=ttl_s),
    )
    db.add(tok)
    db.flush()
    return tok, raw


def consume_auth_token(db: Session, raw_token: str, purpose: str) -> AuthToken | None:
    if not raw_token:
        return None
    tok = db.execute(
        select(AuthToken).where(
            AuthToken.token_hash == hash_key(raw_token),
            AuthToken.purpose == purpose,
            AuthToken.consumed_at.is_(None),
        )
    ).scalar_one_or_none()
    if tok is None:
        return None
    now = utcnow()
    expires = tok.expires_at
    cmp_now = now.replace(tzinfo=None) if expires.tzinfo is None else now
    if expires <= cmp_now:
        return None
    tok.consumed_at = now
    db.flush()
    return tok


def set_session_cookie(response: Response, raw_token: str, settings: Settings) -> None:
    secure = settings.vs_env == "production" or settings.web_origin.startswith("https://")
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=settings.auth_session_ttl_s,
        path="/",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    secure = settings.vs_env == "production" or settings.web_origin.startswith("https://")
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure,
    )


def deliver_auth_email(settings: Settings, *, kind: str, to_email: str, link: str) -> str:
    """Send verification/reset email via Resend when configured, otherwise log the link."""
    if settings.resend_api_key.strip() and settings.auth_email_from.strip():
        subject = "Verify your Video Studio email" if kind == "verify_email" else "Reset your Video Studio password"
        body_text = (
            f"Verify your email by opening this link:\n\n{link}\n"
            if kind == "verify_email"
            else f"Reset your password by opening this link:\n\n{link}\n"
        )
        try:
            resp = httpx.post(
                _RESEND_URL,
                headers={"Authorization": f"Bearer {settings.resend_api_key.strip()}"},
                json={
                    "from": settings.auth_email_from.strip(),
                    "to": [to_email],
                    "subject": subject,
                    "text": body_text,
                },
                timeout=5.0,
            )
            if 200 <= resp.status_code < 300:
                log.info("auth.%s delivery=resend email=%s", kind, to_email)
                return "resend"
            log.warning("auth.%s resend failed (HTTP %s); falling back to log", kind, resp.status_code)
        except httpx.HTTPError as exc:
            log.warning("auth.%s resend error (%s); falling back to log", kind, exc)
    log.info("auth.%s delivery=log email=%s url=%s", kind, to_email, link)
    return "logged"
