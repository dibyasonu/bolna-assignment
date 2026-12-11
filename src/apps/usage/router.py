from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi_pagination.ext.sqlmodel import apaginate

from src.apps.tenants.dependencies import CurrentTenantDep, current_tenant_id
from src.apps.tenants.models import Tenant
from src.apps.tenants.schemas import CurrentTenant
from src.apps.usage import service
from src.apps.usage.schemas import (
    EventsBatchIn,
    EventsFilter,
    EventsPage,
    IngestResult,
    UsageOut,
    UsageQuery,
)
from src.core.database import DbSessionDep
from src.core.rate_limit import read_limit, write_limit

# Router-level check: every route needs a valid tenant key, even one that forgets
# the CurrentTenantDep parameter. FastAPI caches it, so it is still one lookup.
router = APIRouter(tags=["usage"], dependencies=[Depends(current_tenant_id)])


@router.get("/tenant", dependencies=[Depends(read_limit)])
async def get_current_tenant(
    tenant_id: CurrentTenantDep, session: DbSessionDep
) -> CurrentTenant:
    """The tenant your API key belongs to."""
    return CurrentTenant.model_validate(await session.get(Tenant, tenant_id))


@router.post("/events", dependencies=[Depends(write_limit)])
async def ingest_events(
    batch: EventsBatchIn, tenant_id: CurrentTenantDep, session: DbSessionDep
) -> IngestResult:
    """Record up to 1000 events. Re-sent event_ids are counted as duplicates."""
    return await service.ingest_events(session, tenant_id, batch.events)


@router.get("/events", dependencies=[Depends(read_limit)])
async def list_events(
    filters: Annotated[EventsFilter, Query()],
    tenant_id: CurrentTenantDep,
    session: DbSessionDep,
) -> EventsPage:
    """Your raw events, newest first. Pass `next_page` back as `cursor` for more."""
    return await apaginate(session, service.events_query(tenant_id, filters))


@router.get("/usage", dependencies=[Depends(read_limit)])
async def get_usage(
    query: Annotated[UsageQuery, Query()],
    tenant_id: CurrentTenantDep,
    session: DbSessionDep,
) -> UsageOut:
    """Your total of one metric over [from, to), optionally per hour/day/month/group.

    At most 5000 buckets per response; larger answers are rejected with 422.
    Per-call totals (group_by=call_id) come in pages of `size` calls, ordered
    by call_id: pass `next_page` back as `cursor` for more.

    Requests over the tenant's limits get 429 with a Retry-After header.
    """
    return await service.aggregate_usage(session, tenant_id, query)
