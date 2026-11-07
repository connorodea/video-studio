"""Per-request GraphQL context and the bridge from REST handlers to GraphQL errors."""

import uuid
from collections.abc import Callable
from typing import Any

import strawberry
from fastapi import HTTPException
from graphql import GraphQLError
from sqlalchemy.orm import Session
from strawberry.fastapi import BaseContext

_CODES = {
    400: "INVALID",
    401: "UNAUTHENTICATED",
    402: "PAYMENT_REQUIRED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    413: "TOO_LARGE",
    422: "INVALID",
    429: "RATE_LIMITED",
}


class GqlContext(BaseContext):
    def __init__(self, tenant_id: uuid.UUID, db: Session) -> None:
        super().__init__()
        self.tenant_id = tenant_id
        self.db = db


Info = strawberry.Info[GqlContext, None]


def rest[T](fn: Callable[..., T], *args: Any, **kw: Any) -> T:
    """Call a REST handler; its HTTPException becomes a GraphQL error with a stable code."""
    try:
        return fn(*args, **kw)
    except HTTPException as exc:
        code = _CODES.get(exc.status_code, "SERVER_ERROR" if exc.status_code >= 500 else "ERROR")
        raise GraphQLError(str(exc.detail), extensions={"code": code, "status": exc.status_code}) from exc
