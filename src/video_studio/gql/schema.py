"""The GraphQL schema: every slice module's QUERY and MUTATION merged into one."""

import importlib

import strawberry
from graphql import GraphQLError
from strawberry.extensions import MaskErrors, MaxAliasesLimiter, QueryDepthLimiter
from strawberry.tools import merge_types

SLICES = ("jobs", "agent_runs", "assets", "channels", "usage")


def _modules():
    for name in SLICES:
        full = f"video_studio.gql.{name}"
        try:
            yield importlib.import_module(full)
        except ModuleNotFoundError as exc:
            if exc.name != full:
                raise


def _public(error: GraphQLError) -> bool:
    """Validation errors and errors we raised on purpose keep their message; the rest are masked."""
    original = error.original_error
    return original is None or "code" in (error.extensions or {}) or isinstance(original, ValueError)


def build_schema() -> strawberry.Schema:
    mods = list(_modules())
    queries = tuple(m.QUERY for m in mods if getattr(m, "QUERY", None))
    mutations = tuple(m.MUTATION for m in mods if getattr(m, "MUTATION", None))
    return strawberry.Schema(
        query=merge_types("Query", queries),
        mutation=merge_types("Mutation", mutations) if mutations else None,
        extensions=[
            lambda: QueryDepthLimiter(max_depth=8),
            lambda: MaxAliasesLimiter(max_alias_count=20),
            lambda: MaskErrors(should_mask_error=lambda e: not _public(e)),
        ],
    )
