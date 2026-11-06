"""Builds the schema from the slices. Add a slice by appending its Query/Mutation classes below."""

import strawberry
from strawberry.extensions import MaskErrors, MaxAliasesLimiter, QueryDepthLimiter
from strawberry.tools import merge_types

from video_studio.gql import jobs

QUERIES: tuple[type, ...] = (jobs.JobsQuery,)
MUTATIONS: tuple[type, ...] = (jobs.JobsMutation,)

MAX_DEPTH = 8
MAX_ALIASES = 20


def _expected(error) -> bool:
    # Errors raised on purpose (rest() mapping, input checks) keep their message; anything else is masked
    # so a bug never leaks internals.
    original = error.original_error
    return original is None or isinstance(original, ValueError) or "code" in (error.extensions or {})


schema = strawberry.Schema(
    query=merge_types("Query", QUERIES),
    mutation=merge_types("Mutation", MUTATIONS),
    extensions=[
        QueryDepthLimiter(max_depth=MAX_DEPTH),
        MaxAliasesLimiter(max_alias_count=MAX_ALIASES),
        MaskErrors(should_mask_error=lambda e: not _expected(e)),
    ],
)
