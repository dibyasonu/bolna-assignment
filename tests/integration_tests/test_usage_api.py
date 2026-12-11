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


async def test_tenant_shows_whose_key_it_is(client: AsyncClient) -> None:
    """The key resolves to the tenant that owns it."""
    response = await client.get("/v1/tenant")

    assert response.status_code == 200
    assert response.json()["name"] == "acme"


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
        _event("empty-agent", subject=""),  # empty means "no agent" in filters
    ]
    for event in bad[1:]:
        response = await client.post("/v1/events", json={"events": [bad[0], event]})
        assert response.status_code == 422, event

    listed = await client.get("/v1/events")
    assert listed.json()["items"] == []


async def test_empty_subject_filters_events_with_no_agent(client: AsyncClient) -> None:
    """subject= (empty) picks the events that have no agent, in usage and events."""
    await _ingest(client, _event("agent"), _event("none", quantity="5", subject=None))
    window = {"from": "2026-12-01T00:00:00Z", "to": "2026-12-02T00:00:00Z"}

    usage = await client.get(
        "/v1/usage", params=window | {"metric": "call_seconds", "subject": ""}
    )
    events = await client.get("/v1/events", params=window | {"subject": ""})

    assert usage.status_code == 200, usage.text
    assert [b["total"] for b in usage.json()["buckets"]] == ["5.000000"]
    assert [e["event_id"] for e in events.json()["items"]] == ["none"]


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
        "next_page": None,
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


async def test_usage_window_cutting_through_hours(client: AsyncClient) -> None:
    """Whole hours (pre-summed) plus partial edge hours (raw) give exact totals."""
    at = DAY1.replace(hour=10)
    await _ingest(
        client,
        _event(
            "before", quantity="1", occurred_at=(at + timedelta(minutes=15)).isoformat()
        ),
        _event(
            "edge", quantity="2", occurred_at=(at + timedelta(minutes=45)).isoformat()
        ),
        _event(
            "whole", quantity="4", occurred_at=(at + timedelta(minutes=90)).isoformat()
        ),
        _event(
            "tail", quantity="8", occurred_at=(at + timedelta(minutes=122)).isoformat()
        ),
        _event(
            "after",
            quantity="16",
            occurred_at=(at + timedelta(minutes=126)).isoformat(),
        ),
    )
    window = {
        "metric": "call_seconds",
        "from": (at + timedelta(minutes=30)).isoformat(),  # 10:30
        "to": (at + timedelta(minutes=125)).isoformat(),  # 12:05
    }

    total = await client.get("/v1/usage", params=window)
    assert total.json()["buckets"] == [
        {"start": None, "group": None, "total": "14.000000", "count": 3}
    ]

    hourly = await client.get("/v1/usage", params=window | {"granularity": "hour"})
    assert [(b["start"], b["total"]) for b in hourly.json()["buckets"]] == [
        ("2026-12-01T10:00:00Z", "2.000000"),
        ("2026-12-01T11:00:00Z", "4.000000"),
        ("2026-12-01T12:00:00Z", "8.000000"),
    ]

    by_call = await client.get("/v1/usage", params=window | {"group_by": "call_id"})
    assert [(b["group"], b["total"]) for b in by_call.json()["buckets"]] == [
        ("call_1", "14.000000")
    ]


async def test_usage_window_spanning_days(client: AsyncClient) -> None:
    """Whole days, edge hours and edge minutes each come from their own source."""
    start = DAY1.replace(hour=22, minute=30)  # Dec 1 22:30
    end = start + timedelta(days=1, hours=2, minutes=45)  # Dec 3 01:15
    at = [
        ("raw_head", "1", start + timedelta(minutes=10)),  # Dec 1 22:40
        ("hour_head", "2", start + timedelta(minutes=50)),  # Dec 1 23:20
        ("whole_day", "4", start + timedelta(hours=14)),  # Dec 2 12:30
        ("hour_tail", "8", end - timedelta(minutes=50)),  # Dec 3 00:25
        ("raw_tail", "16", end - timedelta(minutes=5)),  # Dec 3 01:10
        ("before", "32", start - timedelta(minutes=1)),
        ("after", "64", end),  # 'to' is exclusive
    ]
    await _ingest(
        client,
        *(_event(i, quantity=q, occurred_at=t.isoformat()) for i, q, t in at),
    )
    window = {
        "metric": "call_seconds",
        "from": start.isoformat(),
        "to": end.isoformat(),
    }

    total = await client.get("/v1/usage", params=window)
    assert total.json()["buckets"] == [
        {"start": None, "group": None, "total": "31.000000", "count": 5}
    ]

    per_day = await client.get("/v1/usage", params=window | {"granularity": "day"})
    assert [(b["start"], b["total"]) for b in per_day.json()["buckets"]] == [
        ("2026-12-01T00:00:00Z", "3.000000"),
        ("2026-12-02T00:00:00Z", "4.000000"),
        ("2026-12-03T00:00:00Z", "24.000000"),
    ]

    per_hour = await client.get("/v1/usage", params=window | {"granularity": "hour"})
    assert [b["total"] for b in per_hour.json()["buckets"]] == [
        "1.000000",
        "2.000000",
        "4.000000",
        "8.000000",
        "16.000000",
    ]


async def test_usage_rejects_too_many_groups(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More buckets than the cap is a 422."""
    monkeypatch.setattr("src.apps.usage.service.MAX_BUCKETS", 2)
    await _ingest(client, *(_event(f"e{i}", subject=f"agent:{i}") for i in range(3)))
    window = {
        "metric": "call_seconds",
        "from": "2026-12-01T00:00:00Z",
        "to": "2026-12-02T00:00:00Z",
    }

    response = await client.get("/v1/usage", params=window | {"group_by": "subject"})
    assert response.status_code == 422, response.text


async def test_usage_per_call_pages_by_call_id(client: AsyncClient) -> None:
    """Per-call totals come in pages; each call is summed over all its events."""
    await _ingest(
        client,
        _event("a1", call_id="call_a", quantity="1"),
        _event("a2", call_id="call_a", quantity="2"),  # same call, summed
        _event("b", call_id="call_b", quantity="4"),
        _event("c", call_id="call_c", quantity="8"),
        _event("none", call_id=None, quantity="16"),  # not part of a call
    )
    params = {
        "metric": "call_seconds",
        "from": "2026-12-01T00:00:00Z",
        "to": "2026-12-02T00:00:00Z",
        "group_by": "call_id",
        "size": "2",
    }

    first = (await client.get("/v1/usage", params=params)).json()
    assert [(b["group"], b["total"]) for b in first["buckets"]] == [
        ("call_a", "3.000000"),
        ("call_b", "4.000000"),
    ]
    assert first["next_page"] == "call_b"

    last = (
        await client.get("/v1/usage", params=params | {"cursor": first["next_page"]})
    ).json()
    assert [(b["group"], b["total"]) for b in last["buckets"]] == [
        ("call_c", "8.000000")
    ]
    assert last["next_page"] is None

    series = await client.get("/v1/usage", params=params | {"granularity": "day"})
    assert series.status_code == 422


async def test_ingest_stores_every_field_in_its_column(client: AsyncClient) -> None:
    """Distinct values per field: a swapped column in the insert SQL shows up."""
    sent = {
        "event_id": "roundtrip-1",
        "metric": "llm_input_tokens",
        "quantity": "12.345678",
        "subject": "agent:alpha",
        "call_id": "call_beta",
        "occurred_at": "2026-12-01T10:00:00Z",
        "properties": {"model": "x", "turns": 3},
    }
    await _ingest(client, sent)

    [stored] = (await client.get("/v1/events")).json()["items"]
    assert {key: stored[key] for key in sent} == sent


async def test_retry_with_same_time_is_a_duplicate(client: AsyncClient) -> None:
    """Dedupe key includes occurred_at: a retried event (sent as-is) is skipped."""
    first = await _ingest(client, _event("x"))
    retry = await _ingest(client, _event("x"))
    assert (first["accepted"], retry["duplicates"]) == (1, 1)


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
