"""Stress test: keep adding users past every target to find where throughput stops.

Used by `make stress` together with locustfile.py, with writers, everyday
readers and heavy readers all at once. Unlike capacity.py it never stops on a
missed target. It stops when more than 5% of requests fail, when throughput has
dropped below its best for two steps in a row, or after the last step. Every
step records throughput, latency per request type and the CPU of each
container, in scripts/loadtest/results/stress.csv.
"""

import csv
import logging
import subprocess
from pathlib import Path
from typing import cast

import gevent
from locust import LoadTestShape
from locust.runners import MasterRunner, Runner
from locust.stats import calculate_response_time_percentile

STEPS = [25, 50, 100, 150, 200, 300, 400, 600]
STEP_SECONDS = 60
SPAWN_RATE = 50
EVENTS_PER_WRITE = 96
MAX_FAIL_RATIO = 0.05
CONTAINERS = ("api", "db", "redis")

OUT = Path("scripts/loadtest/results/stress.csv")
log = logging.getLogger(__name__)


def _kind(method: str, name: str) -> str:
    if method == "POST":
        return "write"
    return "heavy" if "90d" in name else "read"


def _pct(times: dict[int, int], q: float) -> int:
    count = sum(times.values())
    return calculate_response_time_percentile(times, count, q) if count else 0


def _docker_cpu() -> dict[str, float]:
    """CPU % per compose service right now (100 = one full core)."""
    cmd = ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"]
    # Fixed command, no user input.
    out = subprocess.run(cmd, capture_output=True, text=True, check=False).stdout  # noqa: S603
    cpu = {}
    for line in out.splitlines():
        name, pct = line.split()
        service = next((c for c in CONTAINERS if f"-{c}-" in name), None)
        if service:
            cpu[service] = float(pct.rstrip("%"))
    return cpu


class StressLoad(LoadTestShape):
    """Hold each user count for STEP_SECONDS; record everything; never judge."""

    def __init__(self) -> None:
        super().__init__()
        self.step = 0
        self.rows: list[dict[str, object]] = []
        self.seen: dict[tuple[str, str], tuple[int, int, dict[int, int]]] = {}
        self.cpu: list[dict[str, float]] = []
        self.locust_cpu: list[float] = []
        self.sampler: gevent.Greenlet | None = None

    def _sample(self) -> None:
        while True:
            self.cpu.append(_docker_cpu())
            runner = self.runner
            if isinstance(runner, MasterRunner) and runner.clients:
                workers = runner.clients.values()
                self.locust_cpu.append(max(w.cpu_usage for w in workers))
            gevent.sleep(0.5)

    def tick(self) -> tuple[int, int] | None:
        """Called every second by Locust: return (users, spawn rate) or stop."""
        if self.sampler is None:
            self.sampler = gevent.spawn(self._sample)
        if self.get_run_time() >= (self.step + 1) * STEP_SECONDS:
            self._record_step(STEPS[self.step])
            self.step += 1
            if self._should_stop():
                self.sampler.kill()
                self._write()
                return None
        return STEPS[self.step], SPAWN_RATE

    def _should_stop(self) -> bool:
        if self.step == len(STEPS):
            return True
        last = self.rows[-1]
        if cast("float", last["fail_pct"]) > 100 * MAX_FAIL_RATIO:
            return True
        best = max(cast("float", r["req_per_s"]) for r in self.rows)
        recent = [cast("float", r["req_per_s"]) for r in self.rows[-2:]]
        return len(self.rows) >= 3 and all(rate < best for rate in recent)

    def _record_step(self, users: int) -> None:
        """Turn this step's requests and CPU samples into one row."""
        times: dict[str, dict[int, int]] = {"write": {}, "read": {}, "heavy": {}}
        counts = dict.fromkeys(times, 0)
        fails = dict.fromkeys(times, 0)
        runner = cast("Runner", self.runner)  # set by Locust before the first tick
        for key, entry in runner.stats.entries.items():
            before_n, before_f, before_t = self.seen.get(key, (0, 0, {}))
            kind = _kind(entry.method or "", entry.name)
            for ms, n in entry.response_times.items():
                if n > before_t.get(ms, 0):
                    times[kind][ms] = times[kind].get(ms, 0) + n - before_t.get(ms, 0)
            counts[kind] += entry.num_requests - before_n
            fails[kind] += entry.num_failures - before_f
            self.seen[key] = (
                entry.num_requests,
                entry.num_failures,
                dict(entry.response_times),
            )

        total = sum(counts.values())
        row: dict[str, object] = {
            "users": users,
            "req_per_s": round(total / STEP_SECONDS, 1),
            "events_per_s": round(counts["write"] * EVENTS_PER_WRITE / STEP_SECONDS),
            "fail_pct": round(100 * sum(fails.values()) / total, 2) if total else 0,
        }
        for kind, kind_times in times.items():
            row[f"{kind}_per_s"] = round(counts[kind] / STEP_SECONDS, 1)
            for q in (0.5, 0.95, 0.99):
                row[f"{kind}_p{round(q * 100)}_ms"] = _pct(kind_times, q)
            row[f"{kind}_fail_pct"] = (
                round(100 * fails[kind] / counts[kind], 2) if counts[kind] else 0
            )
        # Skip the first 15 s of samples: users are still being added.
        samples = self.cpu[7:] or self.cpu
        for c in CONTAINERS:
            values = [s[c] for s in samples if c in s]
            row[f"{c}_cpu_pct"] = round(sum(values) / len(values)) if values else ""
        row["locust_max_cpu_pct"] = max(self.locust_cpu, default="")
        self.cpu, self.locust_cpu = [], []

        self.rows.append(row)
        log.warning("stress step: %s", row)

    def _write(self) -> None:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        with OUT.open("w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=list(self.rows[0]), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(self.rows)
