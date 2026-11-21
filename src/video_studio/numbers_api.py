"""Phone numbers that receive SMS verification codes (docs/TELNYX_NUMBERS.md).

  GET  /v1/numbers                          this tenant's register: number -> channel label
  GET  /v1/numbers/account                  numbers the Telnyx account owns, and which are in the register
  PUT  /v1/numbers/{phone_number}           bind an account number to a channel label
  GET  /v1/numbers/{phone_number}/code      the latest code for a number, masked unless reveal=true
  POST /v1/telnyx/webhooks/messaging        Telnyx `message.received` webhook (Ed25519 signature required)

A person does every account signup and types the code. Nothing here fills in a form on any platform, and no route
orders a number or spends money.

One Telnyx account serves the whole deployment, so the tenant routes answer only the tenant named in
VS_TELNYX_TENANT_ID. The webhook stores a message only for a number in the register; the body is sealed with
tenant_secrets, and no log line holds more of a code than its last two digits.
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from video_studio.api import DbSession, TenantId
from video_studio.config import get_settings
from video_studio.db import InboundSms, PhoneNumber, utcnow
from video_studio.observability import audit
from video_studio.providers import telnyx_numbers as telnyx
from video_studio.tenant_secrets import SecretError, open_, seal

log = logging.getLogger(__name__)

router = APIRouter()

MAX_WEBHOOK_BYTES = 65_536
MAX_SMS_CHARS = 2000
NOT_ENABLED = "phone numbers are not enabled for this account"

E164Path = Annotated[str, Path(pattern=telnyx.E164.pattern, max_length=16)]


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel_label: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")


class NumberOut(BaseModel):
    phone_number: str
    channel_label: str
    created_at: datetime
    updated_at: datetime
    last_sms_at: datetime | None = None


class AccountNumberOut(BaseModel):
    phone_number: str
    status: str | None
    messaging_profile_id: str | None
    channel_label: str | None


class CodeOut(BaseModel):
    phone_number: str
    channel_label: str
    # The code with all but its last two digits hidden, or the whole code when reveal=true. null: the SMS has no code.
    code: str | None
    masked: bool
    # The whole SMS, only when reveal=true and no code was found in it.
    text: str | None = None
    sender: str
    received_at: datetime
    age_s: int


def _telnyx_tenant(tenant_id: TenantId) -> uuid.UUID:
    """The caller's tenant id, when it is the one tenant allowed to use the deployment's Telnyx account."""
    allowed = get_settings().telnyx_tenant_id.strip().lower()
    if not allowed or str(tenant_id) != allowed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_ENABLED)
    return tenant_id


NumbersTenant = Annotated[uuid.UUID, Depends(_telnyx_tenant)]


def _client() -> telnyx.TelnyxNumbers:
    key = get_settings().telnyx_api_key
    if not key.strip():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "VS_TELNYX_API_KEY is not set on the server")
    return telnyx.TelnyxNumbers(key)


def _account_numbers(phone_number: str | None = None) -> list[dict]:
    try:
        return _client().list_numbers(phone_number)
    except telnyx.TelnyxError as exc:
        # TelnyxError holds a status and Telnyx's error code only.
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None


def _owned(db: DbSession, tenant_id: uuid.UUID, phone_number: str) -> PhoneNumber:
    row = db.execute(
        select(PhoneNumber).where(PhoneNumber.tenant_id == tenant_id, PhoneNumber.phone_number == phone_number)
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "this number is not in your register")
    return row


def _latest(db: DbSession, tenant_id: uuid.UUID, phone_number: str) -> InboundSms | None:
    return db.execute(
        select(InboundSms)
        .where(InboundSms.tenant_id == tenant_id, InboundSms.phone_number == phone_number)
        .order_by(InboundSms.received_at.desc())
        .limit(1)
    ).scalar_one_or_none()


@router.get("/v1/numbers")
def list_numbers(tenant_id: NumbersTenant, db: DbSession) -> list[NumberOut]:
    rows = db.execute(
        select(PhoneNumber).where(PhoneNumber.tenant_id == tenant_id).order_by(PhoneNumber.phone_number)
    ).scalars()
    out = []
    for row in rows:
        last = _latest(db, tenant_id, row.phone_number)
        out.append(
            NumberOut(
                phone_number=row.phone_number,
                channel_label=row.channel_label,
                created_at=row.created_at,
                updated_at=row.updated_at,
                last_sms_at=last.received_at if last else None,
            )
        )
    return out


@router.get("/v1/numbers/account")
def list_account_numbers(tenant_id: NumbersTenant, db: DbSession) -> list[AccountNumberOut]:
    labels = dict(
        db.execute(
            select(PhoneNumber.phone_number, PhoneNumber.channel_label).where(PhoneNumber.tenant_id == tenant_id)
        ).all()
    )
    out = []
    for n in _account_numbers():
        number = n.get("phone_number")
        if not isinstance(number, str):
            continue
        profile = n.get("messaging_profile_id")
        out.append(
            AccountNumberOut(
                phone_number=number,
                status=n.get("status") if isinstance(n.get("status"), str) else None,
                messaging_profile_id=profile if isinstance(profile, str) and profile else None,
                channel_label=labels.get(number),
            )
        )
    return out


@router.put("/v1/numbers/{phone_number}")
def assign_number(phone_number: E164Path, body: AssignIn, tenant_id: NumbersTenant, db: DbSession) -> NumberOut:
    """Bind a number of the Telnyx account to a channel label. A number that is already bound gets the new label."""
    row = db.get(PhoneNumber, phone_number)
    if row is not None and row.tenant_id != tenant_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "this number is bound to another account")
    if row is None:
        match = [n for n in _account_numbers(phone_number) if n.get("phone_number") == phone_number]
        if not match:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "the Telnyx account does not own this number")
        provider_id = match[0].get("id")
        row = PhoneNumber(
            phone_number=phone_number,
            tenant_id=tenant_id,
            channel_label=body.channel_label,
            provider_number_id=provider_id[:64] if isinstance(provider_id, str) else None,
        )
        db.add(row)
    else:
        row.channel_label = body.channel_label
        row.updated_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "this number is bound to another account") from None
    audit("telnyx.number_assigned", number_tail=telnyx.number_tail(phone_number))
    last = _latest(db, tenant_id, phone_number)
    return NumberOut(
        phone_number=row.phone_number,
        channel_label=row.channel_label,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_sms_at=last.received_at if last else None,
    )


@router.get("/v1/numbers/{phone_number}/code")
def latest_code(phone_number: E164Path, tenant_id: NumbersTenant, db: DbSession, reveal: bool = False) -> CodeOut:
    """The latest SMS code for a number. Masked on the server unless reveal=true; a reveal is audited."""
    number = _owned(db, tenant_id, phone_number)
    sms = _latest(db, tenant_id, phone_number)
    if sms is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no SMS has arrived for this number")
    try:
        text = open_(get_settings().signing_secret, tenant_id, sms.text_sealed)
    except SecretError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "the stored SMS cannot be read (was VS_SIGNING_SECRET rotated?)"
        ) from None
    code = telnyx.extract_code(text)
    if reveal:
        audit("telnyx.code_revealed", number_tail=telnyx.number_tail(phone_number), code_tail=telnyx.code_tail(code))
    return CodeOut(
        phone_number=phone_number,
        channel_label=number.channel_label,
        code=(code if reveal else telnyx.mask_code(code)) if code else None,
        masked=not reveal,
        text=text if reveal and not code else None,
        sender=sms.sender,
        received_at=sms.received_at,
        age_s=max(0, int((utcnow() - sms.received_at).total_seconds())),
    )


async def _raw_body(request: Request) -> bytes:
    declared = request.headers.get("content-length", "0")
    if declared.isdigit() and int(declared) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "body too large")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "body too large")
    return body


@router.post("/v1/telnyx/webhooks/messaging", response_model=None)
def telnyx_messaging_webhook(
    request: Request, raw: Annotated[bytes, Depends(_raw_body)], db: DbSession
) -> dict | JSONResponse:
    """Store an inbound SMS for a registered number. Unsigned or badly signed calls are refused; with no public key
    configured every call is refused. No Telnyx call is made here (Telnyx waits 2 seconds for the answer).

    A server-side failure is answered, never raised: an exception that leaves this function reaches Sentry with the
    local variables of each frame, and here those hold the SMS text."""
    try:
        return _store_inbound(request, raw, db)
    except HTTPException as exc:
        if exc.status_code < 500:  # telemetry.scrub drops 4xx events
            raise
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    except Exception as exc:
        db.rollback()
        log.error("telnyx webhook failed (%s)", type(exc).__name__)
        return JSONResponse({"detail": "the message could not be stored"}, status_code=503)


def _store_inbound(request: Request, raw: bytes, db: DbSession) -> dict:
    s = get_settings()
    if not s.telnyx_public_key.strip():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the Telnyx webhook is not configured")
    try:
        event = telnyx.verify_webhook(
            s.telnyx_public_key,
            raw,
            request.headers.get(telnyx.SIGNATURE_HEADER),
            request.headers.get(telnyx.TIMESTAMP_HEADER),
            s.telnyx_webhook_tolerance_s,
        )
    except telnyx.WebhookSignatureError:
        # A fixed text: the reason stays out of the answer, and the body is never echoed.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook signature") from None
    sms = telnyx.inbound_sms(event)
    if sms is None:
        return {"status": "ignored"}
    number = db.execute(select(PhoneNumber).where(PhoneNumber.phone_number.in_(sms["to"][:10]))).scalars().first()
    if number is None:
        return {"status": "ignored"}
    if db.execute(select(InboundSms.id).where(InboundSms.provider_message_id == sms["message_id"][:64])).first():
        return {"status": "duplicate"}
    text = sms["text"][:MAX_SMS_CHARS]
    received_at = _parse_time(sms["received_at"])
    try:
        sealed = seal(s.signing_secret, number.tenant_id, text)
    except SecretError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "VS_SIGNING_SECRET is not set") from None
    tenant_id, phone_number = number.tenant_id, number.phone_number
    db.execute(
        delete(InboundSms).where(
            InboundSms.phone_number == phone_number,
            InboundSms.received_at < received_at - timedelta(seconds=s.telnyx_message_ttl_s),
        )
    )
    db.add(
        InboundSms(
            provider_message_id=sms["message_id"][:64],
            tenant_id=tenant_id,
            phone_number=phone_number,
            sender=sms["sender"][:32],
            text_sealed=sealed,
            received_at=received_at,
        )
    )
    try:
        db.commit()
    except IntegrityError:  # the same message from a retry that raced this call
        db.rollback()
        return {"status": "duplicate"}
    audit(
        "telnyx.sms_received",
        tenant_id=str(tenant_id),
        number_tail=telnyx.number_tail(phone_number),
        code_tail=telnyx.code_tail(telnyx.extract_code(text)),
    )
    return {"status": "stored"}


def _parse_time(value: str | None) -> datetime:
    """Telnyx's received_at, or now when it is missing, unreadable or in the future."""
    now = utcnow()
    try:
        parsed = datetime.fromisoformat(value) if value else now
    except ValueError:
        return now
    if parsed.tzinfo is None or parsed > now:
        return now
    return parsed
