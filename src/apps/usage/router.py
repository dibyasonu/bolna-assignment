from typing import Annotated

from fastapi import APIRouter, Query
from fastapi_pagination.ext.sqlmodel import apaginate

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

router = APIRouter(tags=["usage"])


@router.post("/events")
async def ingest_events(batch: EventsBatchIn, session: DbSessionDep) -> IngestResult:
    """Record up to 1000 events. Re-sent event_ids are counted as duplicates."""
    return await service.ingest_events(session, batch.events)


@router.get("/events")
async def list_events(
    filters: Annotated[EventsFilter, Query()], session: DbSessionDep
) -> EventsPage:
    """Raw events, newest first. Pass `next_page` back as `cursor` for more."""
    return await apaginate(session, service.events_query(filters))


@router.get("/usage")
async def get_usage(
    query: Annotated[UsageQuery, Query()], session: DbSessionDep
) -> UsageOut:
    """Total of one metric over [from, to), optionally per hour/day/month or group."""
    return await service.aggregate_usage(session, query)
