"""Usage slice: plan limits and usage, agent costs, and the agent's memory notes, through the REST handlers."""

import uuid
from datetime import date, datetime

import strawberry

from video_studio import agent_cost_api, agent_memory_api, api, automation_api
from video_studio.gql.context import Info, body, from_rest, rest


@strawberry.type
class AccountLimits:
    monthly_render_seconds: int
    max_concurrent_jobs: int
    max_video_seconds: int
    max_upload_bytes: float  # byte counts outgrow GraphQL's 32-bit Int
    max_upload_seconds: int
    max_upload_storage_bytes: float


@strawberry.type
class AccountUsage:
    period_start: date
    period_end: date
    render_seconds_used: int
    jobs_running: int


@strawberry.type
class Account:
    tenant_id: uuid.UUID
    name: str
    plan: str
    limits: AccountLimits
    usage: AccountUsage

    @classmethod
    def of(cls, out: dict) -> "Account":
        usage = out["usage"]
        return from_rest(
            cls,
            out,
            tenant_id=uuid.UUID(out["tenant_id"]),
            limits=from_rest(AccountLimits, out["limits"]),
            usage=from_rest(
                AccountUsage,
                usage,
                period_start=date.fromisoformat(usage["period_start"]),
                period_end=date.fromisoformat(usage["period_end"]),
            ),
        )


@strawberry.type
class ClaudeCosts:
    reconciled_usd: float
    estimated_usd: float
    charged_usd: float
    reserved_for_reconciled_usd: float
    model_calls: int
    reconciled_calls: int
    estimated_calls: int
    uncertain_calls: int
    refused_calls: int
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int


@strawberry.type
class ProviderCosts:
    recorded_usd: float
    jobs: int
    jobs_with_a_record: int
    agent_recorded_usd: float
    agent_jobs: int
    not_recorded: list[str]


@strawberry.type
class AgentCosts:
    month: str
    model: str
    price_version: str
    tenant_cap_usd: float | None
    claude: ClaudeCosts
    provider: ProviderCosts

    @classmethod
    def of(cls, out: agent_cost_api.CostsOut) -> "AgentCosts":
        return from_rest(
            cls,
            out,
            claude=from_rest(ClaudeCosts, out.claude),
            provider=from_rest(ProviderCosts, out.provider),
        )


@strawberry.type
class AgentNote:
    id: uuid.UUID
    text: str
    source: str
    run_id: uuid.UUID | None
    created_at: datetime

    @classmethod
    def of(cls, out: agent_memory_api.NoteOut) -> "AgentNote":
        return from_rest(cls, out)


@strawberry.type
class WebhookSubscription:
    id: str
    tenant_id: str
    connector: str
    target_url: str
    events: list[str]
    active: bool
    created_at: str

    @classmethod
    def of(cls, out: automation_api.SubscriptionOut) -> "WebhookSubscription":
        return from_rest(cls, out)


@strawberry.type
class WebhookSubscriptionDelivery:
    id: str
    subscription_id: str
    connector: str
    delivery_id: str
    event: str
    status: str
    status_code: int | None
    error: str | None
    target_url: str
    created_at: str

    @classmethod
    def of(cls, out: automation_api.SubscriptionDeliveryOut) -> "WebhookSubscriptionDelivery":
        return from_rest(cls, out)


@strawberry.type
class UsageQuery:
    @strawberry.field
    def account(self, info: Info) -> Account:
        return Account.of(rest(api.account, info.context.tenant_id, info.context.db))

    @strawberry.field
    def agent_costs(self, info: Info, month: str | None = None) -> AgentCosts:
        out = rest(agent_cost_api.agent_costs, info.context.tenant_id, info.context.db, month=month)
        return AgentCosts.of(out)

    @strawberry.field
    def agent_notes(self, info: Info) -> list[AgentNote]:
        outs = rest(agent_memory_api.list_notes, info.context.tenant_id, info.context.db)
        return [AgentNote.of(o) for o in outs]

    @strawberry.field
    def webhook_subscriptions(self, info: Info, connector: str | None = None) -> list[WebhookSubscription]:
        outs = rest(automation_api.list_subscriptions, info.context.tenant_id, connector=connector)
        return [WebhookSubscription.of(o) for o in outs]

    @strawberry.field
    def webhook_subscription(self, info: Info, id: str) -> WebhookSubscription:
        out = rest(automation_api.get_subscription, id, info.context.tenant_id)
        return WebhookSubscription.of(out)

    @strawberry.field
    def webhook_subscription_deliveries(self, info: Info, subscription_id: str) -> list[WebhookSubscriptionDelivery]:
        outs = rest(automation_api.list_subscription_deliveries, subscription_id, info.context.tenant_id)
        return [WebhookSubscriptionDelivery.of(o) for o in outs]


@strawberry.type
class UsageMutation:
    @strawberry.mutation
    def add_agent_note(self, info: Info, text: str) -> AgentNote:
        req = body(agent_memory_api.NoteCreate, text=text)
        return AgentNote.of(rest(agent_memory_api.create_note, req, info.context.tenant_id, info.context.db))

    @strawberry.mutation
    def delete_agent_note(self, info: Info, id: uuid.UUID) -> AgentNote:
        return AgentNote.of(rest(agent_memory_api.delete_note, id, info.context.tenant_id, info.context.db))

    @strawberry.mutation
    def create_webhook_subscription(
        self,
        info: Info,
        connector: str,
        target_url: str,
        events: list[str] | None = None,
    ) -> WebhookSubscription:
        fields: dict[str, object] = {"connector": connector, "target_url": target_url}
        if events is not None:
            fields["events"] = events
        req = body(automation_api.SubscriptionCreateIn, **fields)
        out = rest(automation_api.create_subscription, req, info.context.tenant_id, info.context.db)
        return WebhookSubscription.of(out)

    @strawberry.mutation
    def delete_webhook_subscription(self, info: Info, id: str) -> bool:
        out = rest(automation_api.delete_subscription, id, info.context.tenant_id)
        return bool(out.unsubscribed)


QUERY = UsageQuery
MUTATION = UsageMutation
