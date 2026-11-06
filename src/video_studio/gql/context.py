"""Shared pieces for the GraphQL slices: the per-request context and the REST bridge.

Every resolver calls the REST handler function for the same operation through `rest()`, so the
two surfaces cannot drift: tenant checks, validation and audit events live in one place.
"""

import uuid
from collections.abc import Callable
from typing import Any, TypeVar

import strawberry
from fastapi import HTTPException
from graphql import GraphQLError
from sqlalchemy.orm import Session
from strawberry.fastapi import BaseContext

T = TypeVar("T")

# HTTP status -> stable GraphQL error code, so agents can branch on `extensions.code`.
_CODES = {400: "BAD_REQUEST", 401: "UNAUTHENTICATED", 403: "FORBIDDEN", 404: "NOT_FOUND", 409: "CONFLICT",
          413: "TOO_LARGE", 422: "INVALID", 429: "RATE_LIMITED", 503: "UNAVAILABLE"}


class GqlContext(BaseContext):
    def __init__(self, tenant_id: uuid.UUID, db: Session) -> None:
        super().__init__()
        self.tenant_id = tenant_id
        self.db = db


Info = strawberry.Info[GqlContext, None]


def rest(fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Call a REST handler; turn its HTTPException into a GraphQL error with the same status."""
    try:
        return fn(*args, **kwargs)
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else "request failed"
        raise GraphQLError(detail, extensions={"code": _CODES.get(e.status_code, "ERROR"),
                                               "status": e.status_code}) from None
