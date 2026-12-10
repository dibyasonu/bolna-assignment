"""Step load: double the users every minute until the API misses a target.

Used by `make capacity` together with locustfile.py. Each step is judged on the
requests made during that step only. The run stops at the first failing step,
so the last passing row is the maximum sustainable load. Results are printed
and written to scripts/loadtest/results/capacity.csv.
"""

import csv
import logging
from pathlib import Path
from typing import cast

from locust import LoadTestShape
from locust.runners import Runner
from locust.stats import calculate_response_time_percentile

STEPS = [25, 50, 100, 200, 400, 800, 1600, 3200]
STEP_SECONDS = 60
SPAWN_RATE = 50
EVENTS_PER_WRITE = 96

# Targets from the README: a step fails if any is missed.
READ_P95_MS = 100
WRITE_P95_MS = 200
MAX_FAIL_RATIO = 0.001

OUT = Path("scripts/loadtest/results/capacity.csv")
log = logging.getLogger(__name__)


def _p95(times: dict[int, int]) -> int:
    count = sum(times.values())
    return calculate_response_time_percentile(times, count, 0.95) if count else 0


class StepLoad(LoadTestShape):
    """Hold each user count for STEP_SECONDS, stop at the first failing step."""

    def __init__(self) -> None:
        super().__init__()
        self.step = 0
        self.rows: list[dict[str, object]] = []
        self.seen: dict[tuple[str, str], tuple[int, int, dict[int, int]]] = {}

    def tick(self) -> tuple[int, int] | None:
        """Called every second by Locust: return (users, spawn rate) or stop."""
        if self.get_run_time() >= (self.step + 1) * STEP_SECONDS:
            passed = self._judge_step(STEPS[self.step])
            self.step += 1
            if not passed or self.step == len(STEPS):
                self._write()
                return None
        return STEPS[self.step], SPAWN_RATE

    def _judge_step(self, users: int) -> bool:
        """Compare this step's requests with the targets and record a row."""
        reads: dict[int, int] = {}
        writes: dict[int, int] = {}
        requests = failures = posts = 0
        runner = cast("Runner", self.runner)  # set by Locust before the first tick
        for key, entry in runner.stats.entries.items():
            before_n, before_f, before_t = self.seen.get(key, (0, 0, {}))
            times = {
                ms: n - before_t.get(ms, 0)
                for ms, n in entry.response_times.items()
                if n > before_t.get(ms, 0)
            }
            self.seen[key] = (
                entry.num_requests,
                entry.num_failures,
                dict(entry.response_times),
            )
            n = entry.num_requests - before_n
            requests += n
            failures += entry.num_failures - before_f
            bucket = writes if entry.method == "POST" else reads
            if entry.method == "POST":
                posts += n
            for ms, count in times.items():
                bucket[ms] = bucket.get(ms, 0) + count

        read_p95, write_p95 = _p95(reads), _p95(writes)
        passed = (
            read_p95 <= READ_P95_MS
            and write_p95 <= WRITE_P95_MS
            and failures <= MAX_FAIL_RATIO * requests
        )
        row: dict[str, object] = {
            "users": users,
            "req_per_s": round(requests / STEP_SECONDS, 1),
            "events_per_s": round(posts * EVENTS_PER_WRITE / STEP_SECONDS),
            "read_p95_ms": read_p95,
            "write_p95_ms": write_p95,
            "fail_pct": round(100 * failures / requests, 2) if requests else 0,
            "result": "PASS" if passed else "FAIL",
        }
        self.rows.append(row)
        log.warning("capacity step: %s", row)
        return passed

    def _write(self) -> None:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        with OUT.open("w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=list(self.rows[0]), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(self.rows)
