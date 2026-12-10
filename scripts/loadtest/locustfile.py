"""Concurrent read/write load against the usage API.

Run with `make loadtest` (local) or `make loadtest host=https://...` (prod),
then open http://localhost:8089 to start it and watch live charts.
Needs seeded tenants: API keys are read from .seed/tenant_keys.csv.

Writers post batches of events; readers query usage the way a dashboard would.
Each simulated user acts as one random seeded tenant.
"""

import csv
import random
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from locust import FastHttpUser, between, task

KEYS_FILE = Path(".seed/tenant_keys.csv")
BATCH_SIZE = 100
METRICS = [
    "call_seconds",
    "stt_seconds",
    "tts_characters",
    "llm_input_tokens",
    "llm_output_tokens",
]

with KEYS_FILE.open() as f:
    API_KEYS = [row["api_key"] for row in csv.DictReader(f)]


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class TenantUser(FastHttpUser):
    """Base: picks one tenant's API key for the whole session."""

    abstract = True

    def on_start(self) -> None:
        """Choose the tenant this simulated user acts as."""
        self.headers = {"Authorization": f"Bearer {random.choice(API_KEYS)}"}


class Writer(TenantUser):
    """A tenant's backend reporting usage in batches."""

    weight = 1
    wait_time = between(0.1, 0.5)

    @task
    def ingest_batch(self) -> None:
        """POST a batch of fresh events from the last few minutes."""
        now = datetime.now(UTC)
        events = [
            {
                "event_id": str(uuid.uuid4()),
                "metric": random.choice(METRICS),
                "quantity": round(random.uniform(1, 600), 2),
                "subject": f"agent:{random.randint(1, 20)}",
                "call_id": f"load_{uuid.uuid4().hex[:12]}",
                "occurred_at": _iso(now - timedelta(seconds=random.randint(0, 300))),
            }
            for _ in range(BATCH_SIZE)
        ]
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
