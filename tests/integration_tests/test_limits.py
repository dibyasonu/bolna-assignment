from datetime import UTC, datetime

import pytest
from httpx import AsyncClient

from src.core.config import settings


@pytest.fixture
def client(client: AsyncClient, tenant_headers: dict[str, str]) -> AsyncClient:
    """Every request in this module is made as one tenant."""
    client.headers.update(tenant_headers)
    return client


async def test_writes_over_the_rate_get_429(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One write a second: the second write right away is refused with Retry-After."""
    monkeypatch.setattr(settings, "rate_limit_writes_per_second", 1)
    event = {
        "event_id": "e1",
        "metric": "call_seconds",
        "quantity": "1",
        "occurred_at": datetime.now(UTC).isoformat(),
    }

    first = await client.post("/v1/events", json={"events": [event]})
    second = await client.post("/v1/events", json={"events": [event]})

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.headers["Retry-After"] == "1"
