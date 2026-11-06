"""POST/GET /v1/graphql: the same tenant API key auth, rate limits and handlers as REST."""

from strawberry.fastapi import GraphQLRouter

from video_studio.api import DbSession, TenantId
from video_studio.gql.context import GqlContext
from video_studio.gql.schema import schema


def _context(tenant_id: TenantId, db: DbSession) -> GqlContext:
    return GqlContext(tenant_id, db)


router = GraphQLRouter(schema, path="/v1/graphql", context_getter=_context)
