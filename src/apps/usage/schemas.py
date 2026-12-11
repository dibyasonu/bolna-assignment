from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Self

from fastapi import Query
from fastapi_pagination.cursor import CursorPage
from fastapi_pagination.customization import (
    CustomizedPage,
    UseIncludeTotal,
    UseParamsFields,
)
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from src.apps.usage.models import Metric, Unit

# Clients may run slightly ahead of our clock; anything further out is a bug.
MAX_FUTURE_SKEW = timedelta(hours=24)


class EventIn(BaseModel):
    """One usage event as sent by a client."""

    event_id: str = Field(min_length=1, max_length=128)
    metric: Metric
    quantity: Decimal = Field(ge=0, max_digits=20, decimal_places=6)
    # Empty is refused: in filters an empty subject means "no agent".
    subject: str | None = Field(default=None, min_length=1, max_length=128)
    call_id: str | None = Field(default=None, max_length=128)
    occurred_at: AwareDatetime
    properties: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _not_in_future(self) -> Self:
        if self.occurred_at > datetime.now(UTC) + MAX_FUTURE_SKEW:
            msg = "occurred_at is more than 24h in the future"
            raise ValueError(msg)
        return self


class EventsBatchIn(BaseModel):
    """A batch of events, stored all-or-nothing."""

    events: list[EventIn] = Field(min_length=1, max_length=1000)


class IngestResult(BaseModel):
    """How many events were stored and how many were already known."""

    accepted: int
    duplicates: int


class EventOut(BaseModel):
    """A stored usage event."""

    model_config = ConfigDict(from_attributes=True)

    event_id: str
    metric: Metric
    quantity: Decimal
    subject: str | None
    call_id: str | None
    occurred_at: datetime
    received_at: datetime
    properties: dict[str, Any]


# Newest-first cursor pages; `size` defaults to 100, capped at 1000. No total:
# that would be a COUNT(*) over the whole table on every page.
EventsPage = CustomizedPage[
    CursorPage[EventOut],
    UseIncludeTotal(False),
    UseParamsFields(size=Query(100, ge=1, le=1000, description="Page size")),
]


class EventsFilter(BaseModel):
    """Optional filters for listing raw events."""

    metric: Metric | None = None
    subject: str | None = Field(None, description="Agent; empty = no agent")
    call_id: str | None = None
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None


class Granularity(StrEnum):
    """Bucket size for usage series."""

    HOUR = "hour"
    DAY = "day"
    MONTH = "month"


class GroupBy(StrEnum):
    """Column usage can be split by."""

    SUBJECT = "subject"
    CALL_ID = "call_id"


# Most buckets one /v1/usage response may hold, so one request cannot make the
# database sum and the API return millions of rows (e.g. group_by=call_id).
MAX_BUCKETS = 5000

TOO_MANY_BUCKETS = (
    f"More than {MAX_BUCKETS} buckets: shorten the range, use a coarser "
    "granularity, or filter by subject or call_id"
)


class UsageQuery(BaseModel):
    """Which usage to aggregate: one metric over [from, to)."""

    metric: Metric
    from_: AwareDatetime = Field(alias="from")
    to: AwareDatetime
    granularity: Granularity | None = None
    group_by: GroupBy | None = None
    subject: str | None = Field(None, description="Agent; empty = no agent")
    call_id: str | None = None
    # Per-call totals (group_by=call_id) grow with traffic, so they come in
    # pages ordered by call_id: pass a response's next_page back as cursor.
    cursor: str | None = Field(None, description="group_by=call_id: next_page")
    size: int = Field(100, ge=1, le=1000, description="group_by=call_id: page size")

    @model_validator(mode="after")
    def _range_is_forward(self) -> Self:
        if self.from_ >= self.to:
            msg = "'from' must be before 'to'"
            raise ValueError(msg)
        if self.group_by == GroupBy.CALL_ID and self.granularity is not None:
            msg = "group_by=call_id gives one total per call; drop granularity"
            raise ValueError(msg)
        return self


class UsageBucket(BaseModel):
    """Total for one time bucket and/or group. Missing keys mean "not split"."""

    start: datetime | None = None
    group: str | None = None
    total: Decimal
    count: int


class UsageOut(BaseModel):
    """Aggregated usage for one metric."""

    metric: Metric
    unit: Unit
    granularity: Granularity | None
    group_by: GroupBy | None
    buckets: list[UsageBucket]
    # group_by=call_id only: the cursor for the next page, None on the last.
    next_page: str | None = None
