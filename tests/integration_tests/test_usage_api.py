from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

DAY1 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
DAY2 = DAY1 + timedelta(days=1)


@pytest.fixture
def client(client: AsyncClient, tenant_headers: dict[str, str]) -> AsyncClient:
    """Every request in this module is made as one tenant."""
    client.headers.update(tenant_headers)
    return client


def _event(event_id: str, **overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "metric": "call_seconds",
        "quantity": "60",
        "subject": "agent:support-bot",
        "call_id": "call_1",
        "occurred_at": DAY1.isoformat(),
    }
    return event | overrides


async def _ingest(client: AsyncClient, *events: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/v1/events", json={"events": list(events)})
    assert response.status_code == 200, response.text
    return response.json()


async def test_ingest_counts_duplicates_within_and_across_batches(
    client: AsyncClient,
) -> None:
    """Re-sent event_ids are skipped and reported, never stored twice."""
    first = await _ingest(client, _event("e1"), _event("e2"), _event("e1"))
    assert first == {"accepted": 2, "duplicates": 1}

    retry = await _ingest(client, _event("e2"), _event("e3"))
    assert retry == {"accepted": 1, "duplicates": 1}


async def test_ingest_rejects_whole_batch_on_one_bad_event(client: AsyncClient) -> None:
    """One invalid event fails the batch with 422 and stores nothing."""
    bad = [
        _event("ok"),
        _event("naive", occurred_at="2026-12-01T10:00:00"),  # no time zone
        _event("unknown", metric="llm_tokns"),
        _event(
            "future", occurred_at=(datetime.now(UTC) + timedelta(days=2)).isoformat()
        ),
        _event("negative", quantity="-1"),
    ]
    for event in bad[1:]:
        response = await client.post("/v1/events", json={"events": [bad[0], event]})
        assert response.status_code == 422, event

    listed = await client.get("/v1/events")
    assert listed.json()["items"] == []


async def test_usage_total_series_and_grouping(client: AsyncClient) -> None:
    """Totals per day and per subject add up over [from, to), at numeric(20,6) scale."""
    await _ingest(
        client,
        _event("a", quantity="60.000000"),
        _event("b", quantity="30.5", subject="agent:sales-bot", call_id="call_2"),
        _event("c", quantity="10", occurred_at=DAY2.isoformat()),
        _event("d", metric="llm_input_tokens", quantity="999"),  # other metric
    )
    window = {"metric": "call_seconds", "from": "2026-12-01T00:00:00Z"}

    total = await client.get(
        "/v1/usage", params=window | {"to": "2026-12-03T00:00:00Z"}
    )
    assert total.status_code == 200, total.text
    assert total.json() == {
        "metric": "call_seconds",
        "unit": "seconds",
        "granularity": None,
        "group_by": None,
        "buckets": [{"start": None, "group": None, "total": "100.500000", "count": 3}],
    }

    per_day = await client.get(
        "/v1/usage",
        params=window | {"to": "2026-12-03T00:00:00Z", "granularity": "day"},
    )
    assert [(b["start"], b["total"]) for b in per_day.json()["buckets"]] == [
        ("2026-12-01T00:00:00Z", "90.500000"),
        ("2026-12-02T00:00:00Z", "10.000000"),
    ]

    per_subject = await client.get(
        "/v1/usage",
        params=window | {"to": "2026-12-02T00:00:00Z", "group_by": "subject"},
    )
    assert [(b["group"], b["total"]) for b in per_subject.json()["buckets"]] == [
        ("agent:sales-bot", "30.500000"),
        ("agent:support-bot", "60.000000"),
    ]


async def test_usage_rejects_backwards_range(client: AsyncClient) -> None:
    """'from' must come before 'to'."""
    response = await client.get(
        "/v1/usage",
        params={
            "metric": "call_seconds",
            "from": "2026-12-02T00:00:00Z",
            "to": "2026-12-01T00:00:00Z",
        },
    )
    assert response.status_code == 422


async def test_list_events_pages_newest_first(client: AsyncClient) -> None:
    """Cursor pages walk all matching events newest first, without gaps."""
    await _ingest(
        client,
        *[
            _event(f"e{i}", occurred_at=(DAY1 + timedelta(minutes=i)).isoformat())
            for i in range(5)
        ],
        _event("other", metric="tts_characters"),
    )

    seen: list[str] = []
    params: dict[str, Any] = {"metric": "call_seconds", "size": 2}
    while True:
        page = (await client.get("/v1/events", params=params)).json()
        seen += [event["event_id"] for event in page["items"]]
        if not page["next_page"]:
            break
        params["cursor"] = page["next_page"]

    assert seen == ["e4", "e3", "e2", "e1", "e0"]
