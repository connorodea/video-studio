"""Per-request GraphQL context and the bridge from REST handlers to GraphQL errors."""

import dataclasses
import uuid
from collections.abc import Callable
from typing import Any

import strawberry
from fastapi import HTTPException
from graphql import GraphQLError
from pydantic import BaseModel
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


def from_rest[T](cls: type[T], out: BaseModel, **overrides: Any) -> T:
    """Build a GraphQL type from a REST model, reading by name only the fields the GraphQL type declares.

    A REST field the GraphQL type does not declare is ignored, so a field added to the REST model cannot
    crash a resolver. A declared field the REST model lacks raises AttributeError: that is a real bug.
    """
    data = {f.name: getattr(out, f.name) for f in dataclasses.fields(cls) if f.name not in overrides}
    return cls(**data, **overrides)


def rest[T](fn: Callable[..., T], *args: Any, **kw: Any) -> T:
    """Call a REST handler; its HTTPException becomes a GraphQL error with a stable code."""
    try:
        return fn(*args, **kw)
    except HTTPException as exc:
        code = _CODES.get(exc.status_code, "SERVER_ERROR" if exc.status_code >= 500 else "ERROR")
        raise GraphQLError(str(exc.detail), extensions={"code": code, "status": exc.status_code}) from exc
