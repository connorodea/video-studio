"""Builds the schema from the slices.

Each slice module in SLICES defines `QUERY` (a strawberry type) and, if it has writes, `MUTATION`.
Adding a slice = add its module name here; slice modules never edit this file's logic.
"""

import importlib

import strawberry
from strawberry.extensions import MaskErrors, MaxAliasesLimiter, QueryDepthLimiter
from strawberry.tools import merge_types

SLICES = ("jobs", "agent_runs", "assets", "channels", "usage")

MAX_DEPTH = 8
MAX_ALIASES = 20


def _collect(attr: str) -> tuple[type, ...]:
    found = []
    for name in SLICES:
        try:
            module = importlib.import_module(f"video_studio.gql.{name}")
        except ModuleNotFoundError as e:
            if e.name != f"video_studio.gql.{name}":
                raise
            continue  # slice not built yet
        cls = getattr(module, attr, None)
        if cls is not None:
            found.append(cls)
    return tuple(found)


def _expected(error) -> bool:
    # Errors raised on purpose (rest() mapping, input checks) keep their message; anything else is masked
    # so a bug never leaks internals.
    original = error.original_error
    return original is None or isinstance(original, ValueError) or "code" in (error.extensions or {})


schema = strawberry.Schema(
    query=merge_types("Query", _collect("QUERY")),
    mutation=merge_types("Mutation", _collect("MUTATION")),
    extensions=[
        QueryDepthLimiter(max_depth=MAX_DEPTH),
        MaxAliasesLimiter(max_alias_count=MAX_ALIASES),
        MaskErrors(should_mask_error=lambda e: not _expected(e)),
    ],
)
