"""Concurrent read/write load against the usage API.

Run `make loadtest` (local) or `make loadtest host=https://...` (prod); it serves
the live UI on http://localhost:8089 until stopped with Ctrl+C.
Needs seeded tenants: API keys are read from .seed/tenant_keys.csv.

Writers post whole calls, built with the same per-call ratios as scripts/seed.py;
readers query usage the way a dashboard would. Each simulated user acts as one
random seeded tenant.
"""

import csv
import random
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from locust import FastHttpUser, between, task

KEYS_FILE = Path(".seed/tenant_keys.csv")
CALLS_PER_BATCH = 16  # x 6 metrics = 96 events per request
METRICS = [
    "call_seconds",
    "stt_seconds",
    "tts_characters",
    "llm_input_tokens",
    "llm_cached_input_tokens",
    "llm_output_tokens",
]

with KEYS_FILE.open() as f:
    _ROWS = sorted(csv.DictReader(f), key=lambda row: int(row["tenant_id"]))
API_KEYS = [row["api_key"] for row in _ROWS]
# The seed gives the lowest tenant id the most data (about 10.8M events).
BIGGEST_TENANT_KEY = API_KEYS[0]


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _call_events(now: datetime) -> list[dict[str, Any]]:
    """The 6 usage events of one call; same ratios as scripts/seed.py."""
    seconds = Decimal(random.uniform(10, 600)).quantize(Decimal("0.01"))
    llm_input = round(seconds * 40)
    quantities = {
        "call_seconds": seconds,
        "stt_seconds": (seconds * Decimal("0.6")).quantize(Decimal("0.01")),
        "tts_characters": round(seconds * 12),
        "llm_input_tokens": llm_input,
        "llm_cached_input_tokens": round(llm_input * random.uniform(0.3, 0.8)),
        "llm_output_tokens": round(seconds * 8),
    }
    call_id = f"load_{uuid.uuid4().hex[:16]}"
    shared = {
        # Every seeded tenant has at least 3 agents.
        "subject": f"agent:{random.randint(1, 3)}",
        "call_id": call_id,
        "occurred_at": _iso(now - timedelta(seconds=random.randint(0, 300))),
    }
    return [
        {
            "event_id": f"{call_id}-{metric}",
            "metric": metric,
            "quantity": str(quantity),
            **shared,
            **(
                {"properties": {"provider": "openai", "model": "gpt-4o"}}
                if metric.startswith("llm_")
                else {}
            ),
        }
        for metric, quantity in quantities.items()
    ]


class TenantUser(FastHttpUser):
    """Base: picks one tenant's API key for the whole session."""

    abstract = True

    def on_start(self) -> None:
        """Choose the tenant this simulated user acts as."""
        self.headers = {"Authorization": f"Bearer {random.choice(API_KEYS)}"}

    def _usage(self, name: str, days: int, **params: str) -> None:
        now = datetime.now(UTC)
        query = {
            "metric": random.choice(METRICS),
            "from": _iso(now - timedelta(days=days)),
            "to": _iso(now),
            **params,
        }
        self.client.get(
            "/v1/usage",
            params=query,
            headers=self.headers,
            name=f"GET /v1/usage {name}",
        )


class Writer(TenantUser):
    """A tenant's backend reporting finished calls in batches."""

    weight = 1
    wait_time = between(0.1, 0.5)

    @task
    def ingest_batch(self) -> None:
        """POST the events of 16 calls that ended in the last few minutes."""
        now = datetime.now(UTC)
        events = [e for _ in range(CALLS_PER_BATCH) for e in _call_events(now)]
        self.client.post(
            "/v1/events",
            json={"events": events},
            headers=self.headers,
            name="POST /v1/events",
        )


class Reader(TenantUser):
    """A tenant's dashboard reading usage."""

    weight = 3
    wait_time = between(0.1, 0.5)

    @task(3)
    def usage_total_30d(self) -> None:
        """This month's total."""
        self._usage("total 30d", 30)

    @task(2)
    def usage_per_day_30d(self) -> None:
        """Daily chart for the last 30 days."""
        self._usage("per day 30d", 30, granularity="day")

    @task(1)
    def usage_by_agent_7d(self) -> None:
        """Which agent used the most this week."""
        self._usage("by agent 7d", 7, group_by="subject")

    @task(1)
    def events_page(self) -> None:
        """Latest raw events."""
        self.client.get(
            "/v1/events",
            params={"size": "50"},
            headers=self.headers,
            name="GET /v1/events",
        )


class HeavyReader(TenantUser):
    """Worst case: the biggest tenant running the most expensive aggregations.

    Not in the default mix; select it with `make capacity profile=read-heavy`.
    group_by=call_id over 90 days is left out: it returns one bucket per call
    (about 1.8M) because /v1/usage has no bucket cap yet.
    """

    weight = 3
    wait_time = between(0.1, 0.5)

    def on_start(self) -> None:
        """Always act as the biggest tenant."""
        self.headers = {"Authorization": f"Bearer {BIGGEST_TENANT_KEY}"}

    @task(3)
    def usage_total_90d(self) -> None:
        """Whole-history total: every row of one metric."""
        self._usage("total 90d", 90)

    @task(2)
    def usage_per_hour_90d(self) -> None:
        """Hourly chart over 90 days: 2,160 buckets."""
        self._usage("per hour 90d", 90, granularity="hour")

    @task(1)
    def usage_by_agent_per_day_90d(self) -> None:
        """Daily per-agent breakdown over 90 days: about 4,500 buckets."""
        self._usage("by agent per day 90d", 90, granularity="day", group_by="subject")
