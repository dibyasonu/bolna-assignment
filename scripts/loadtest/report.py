"""Draw the performance charts and tables from docs/perf/*.csv.

Run with `make perf-report` (also run by `make capacity run=N`). Inputs:
  docs/perf/runs.csv              run number and label, one row per run
  docs/perf/run<N>-<profile>.csv  capacity steps, as written by capacity.py
  docs/perf/run<N>-stress.csv     stress steps, as written by stress.py
  docs/perf/run<N>.md             what changed in that run and what it showed
Outputs:
  docs/perf/<profile>.png         one chart per profile, every run side by side
  docs/perf/stress.png            the stress test: requests/s per step, every run
  docs/perf/timeline.png          the README chart: throughput and p95 per run
  src/static/timeline.json        the same numbers for the /ui/timeline page
  docs/performance.md             the part between the "generated" markers
"""

import csv
import json
import re
from pathlib import Path
from typing import Any

import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

from scripts.loadtest.capacity import MAX_FAIL_RATIO, READ_P95_MS, WRITE_P95_MS

PERF = Path("docs/perf")
DOC = Path("docs/performance.md")
TIMELINE_JSON = Path("src/static/timeline.json")
START, END = "<!-- generated:start -->", "<!-- generated:end -->"

# profile: (throughput column, its label, p95 column, its target in ms)
PROFILES = {
    "normal": ("req_per_s", "Requests/s", "read_p95_ms", READ_P95_MS),
    "read-heavy": ("req_per_s", "Requests/s", "read_p95_ms", READ_P95_MS),
    "write-heavy": ("events_per_s", "Events/s", "write_p95_ms", WRITE_P95_MS),
}
# Categorical slots in fixed order: run 1 blue, run 2 orange, run 3 aqua, ...
COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"]
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"


def _read(path: Path) -> list[dict[str, str]]:
    with path.open() as f:
        return list(csv.DictReader(f))


def _runs() -> list[tuple[int, str]]:
    return [(int(r["run"]), r["label"]) for r in _read(PERF / "runs.csv")]


def _steps(run: int, profile: str) -> list[dict[str, str]]:
    path = PERF / f"run{run}-{profile}.csv"
    return _read(path) if path.exists() else []


def chart(profile: str, runs: list[tuple[int, str]]) -> None:
    """Grouped bars per user step: throughput on top, p95 below."""
    rate, rate_label, p95, target = PROFILES[profile]
    data = {run: {int(s["users"]): s for s in _steps(run, profile)} for run, _ in runs}
    users = sorted({u for steps in data.values() for u in steps})
    width = 0.8 / len(runs)

    fig, (top, bottom) = plt.subplots(
        2, 1, figsize=(8, 6.6), sharex=True, height_ratios=[1, 1]
    )
    for i, (run, label) in enumerate(runs):
        color = COLORS[i % len(COLORS)]
        for x, u in enumerate(users):
            step = data[run].get(u)
            if step is None:
                continue
            failed = step["result"] == "FAIL"
            style = {
                "color": color,
                "alpha": 0.45 if failed else 1.0,
                "hatch": "///" if failed else None,
                "edgecolor": "white",
                "linewidth": 2,
            }
            pos = x + (i - (len(runs) - 1) / 2) * width
            top.bar(pos, float(step[rate]), width, **style)
            bottom.bar(pos, max(float(step[p95]), 1), width, **style)
        top.bar(0, 0, 0, color=color, label=label)  # legend entry

    top.bar(
        0,
        0,
        0,
        color="#bbbbbb",
        hatch="///",
        edgecolor="white",
        label="missed a target",
    )
    bottom.axhline(target, color=MUTED, linewidth=1)
    bottom.text(
        max(len(users), 4) - 0.5,
        target * 1.15,
        f"target {target} ms",
        ha="right",
        color=MUTED,
    )
    bottom.set_yscale("log")
    bottom.set_ylim(bottom=1)
    bottom.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
    bottom.yaxis.set_minor_formatter(FuncFormatter(lambda *_: ""))

    top.set_ylabel(rate_label, color=TEXT)
    top.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,g}"))
    bottom.set_ylabel(f"{p95.split('_')[0].capitalize()} p95 (ms, log)", color=TEXT)
    bottom.set_xlabel("Simulated users (each step held 60 s)", color=TEXT)
    bottom.set_xticks(range(len(users)), [str(u) for u in users])
    # Room for at least 4 steps, so bars keep the same width across charts.
    bottom.set_xlim(-0.5, max(len(users), 4) - 0.5)
    top.set_title(
        f"{profile}: throughput and latency per step, by run",
        color=TEXT,
        loc="left",
    )
    handles, labels = top.get_legend_handles_labels()
    rows = -(-len(labels) // 3)
    fig.legend(handles, labels, frameon=False, loc="lower center", ncol=3)
    for ax in (top, bottom):
        ax.grid(axis="y", color=GRID, linewidth=1)
        ax.set_axisbelow(True)
        ax.spines[["top", "right"]].set_visible(False)
        ax.spines[["left", "bottom"]].set_color(GRID)
        ax.tick_params(colors=MUTED)
    fig.tight_layout(rect=(0, 0.04 * rows, 1, 1))
    fig.savefig(PERF / f"{profile}.png", dpi=150)
    plt.close(fig)


def _num(value: str) -> str:
    """Whole number with thousands separators, halves rounded up (308.5 -> 309)."""
    return f"{int(float(value) + 0.5):,}"


def _fmt(value: str, unit: str = "") -> str:
    return "—" if float(value) == 0 and unit == " ms" else f"{_num(value)}{unit}"


def _why(step: dict[str, str]) -> str:
    """Which targets a failing step missed."""
    missed = [
        name
        for name, value, limit in (
            ("read p95", float(step["read_p95_ms"]), READ_P95_MS),
            ("write p95", float(step["write_p95_ms"]), WRITE_P95_MS),
            ("errors", float(step["fail_pct"]), 100 * MAX_FAIL_RATIO),
        )
        if value > limit
    ]
    return "FAIL: " + ", ".join(missed)


def table(steps: list[dict[str, str]], profile: str) -> str:
    """One markdown table; the same columns for every run and profile."""
    rate = PROFILES[profile][0]
    passed = [s for s in steps if s["result"] == "PASS"]
    best = passed[-1]["users"] if passed else None
    lines = [
        "| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in steps:
        is_max = s["users"] == best
        result = "PASS (max)" if is_max else s["result"]
        if result == "FAIL":
            result = _why(s)
        cells = [
            s["users"],
            _num(s["req_per_s"]),
            _fmt(s["events_per_s"]),
            _fmt(s["read_p95_ms"], " ms"),
            _fmt(s["write_p95_ms"], " ms"),
            f"{float(s['fail_pct']):g}%",
            result,
        ]
        if is_max:
            key = 2 if rate == "events_per_s" else 1
            cells[0], cells[key], cells[6] = (f"**{cells[i]}**" for i in (0, key, 6))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _max(steps: list[dict[str, str]], profile: str) -> str:
    rate = PROFILES[profile][0]
    passed = [s for s in steps if s["result"] == "PASS"]
    if not passed:
        return f"fails at {steps[0]['users']} users" if steps else "not run"
    s = passed[-1]
    unit = "events/s" if rate == "events_per_s" else "req/s"
    return f"{s['users']} users, {_num(s[rate])} {unit}"


def _stress(run: int) -> list[dict[str, str]]:
    path = PERF / f"run{run}-stress.csv"
    return _read(path) if path.exists() else []


def _ms(value: str) -> str:
    v = float(value)
    return f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


def stress_table(steps: list[dict[str, str]]) -> str:
    """Every step of the stress test, p50 / p95 / p99 for each kind of traffic."""
    best = max(steps, key=lambda s: float(s["req_per_s"]))["users"]
    lines = [
        (
            "| Users | Req/s | Events/s | Writes p50 / p95 / p99 "
            "| Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 "
            "| Errors | API cores (of 2) | DB cores (of 4) |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in steps:
        cells = [
            s["users"],
            _num(s["req_per_s"]),
            _num(s["events_per_s"]),
            *(
                " / ".join(_ms(s[f"{kind}_{q}_ms"]) for q in ("p50", "p95", "p99"))
                for kind in ("write", "read", "heavy")
            ),
            f"{float(s['fail_pct']):g}%",
            f"{float(s['api_cpu_pct']) / 100:.1f}",
            f"{float(s['db_cpu_pct']) / 100:.1f}",
        ]
        if s["users"] == best:
            cells[0], cells[1] = f"**{cells[0]}**", f"**{cells[1]}** (peak)"
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def stress_chart(runs: list[tuple[int, str]]) -> None:
    """Requests/s as users grow, one line per run."""
    fig, ax = plt.subplots(figsize=(8, 4.4))
    steps = sorted({int(s["users"]) for run, _ in runs for s in _stress(run)})
    for i, (run, label) in enumerate(runs):
        data = _stress(run)
        if not data:
            continue
        x = [steps.index(int(s["users"])) for s in data]
        y = [float(s["req_per_s"]) for s in data]
        ax.plot(
            x,
            y,
            color=COLORS[i % len(COLORS)],
            linewidth=2,
            marker="o",
            ms=5,
            label=label,
        )
    ax.set_xticks(range(len(steps)), [str(u) for u in steps])
    ax.set_xlabel("Simulated users (each step held 60 s)", color=TEXT)
    ax.set_ylabel("Requests/s", color=TEXT)
    ax.set_ylim(bottom=0)
    ax.set_title(
        "stress: all traffic at once, requests/s per step, by run",
        color=TEXT,
        loc="left",
    )
    handles, labels = ax.get_legend_handles_labels()
    rows = -(-len(labels) // 3)
    fig.legend(handles, labels, frameon=False, loc="lower center", ncol=3)
    ax.grid(axis="y", color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(GRID)
    ax.tick_params(colors=MUTED)
    fig.tight_layout(rect=(0, 0.06 * rows, 1, 1))
    fig.savefig(PERF / "stress.png", dpi=150)
    plt.close(fig)


def _stress_peak(steps: list[dict[str, str]]) -> str:
    if not steps:
        return "not run"
    s = max(steps, key=lambda s: float(s["req_per_s"]))
    return f"{_num(s['req_per_s'])} req/s at {s['users']} users"


def generated_section(runs: list[tuple[int, str]]) -> str:
    """Summary, charts, and one identically shaped section per run."""
    out = [
        "## Summary",
        "",
        "Max load that meets every target, per run (higher is better).",
        "",
        "| Run | " + " | ".join(f"`{p}`" for p in PROFILES) + " | `stress` peak |",
        "|---|" + "---|" * (len(PROFILES) + 1),
    ]
    for run, label in runs:
        cells = [_max(_steps(run, p), p) for p in PROFILES]
        cells.append(_stress_peak(_stress(run)))
        out.append(f"| {label} | " + " | ".join(cells) + " |")
    out += ["", "## Charts", ""]
    out += [
        (
            "Each color is a run; hatched bars missed a target. Top: throughput."
            " Bottom: p95 latency against its target (log scale)."
        ),
        "",
    ]
    out += [f"![{p}](perf/{p}.png)\n" for p in (*PROFILES, "stress")]
    for run, label in runs:
        out += [f"## {label}", ""]
        tables = "\n\n".join(
            f"### `{p}`\n\n"
            + (table(steps, p) if (steps := _steps(run, p)) else "Not run.")
            for p in PROFILES
        )
        if stress := _stress(run):
            tables += "\n\n### `stress`\n\n" + stress_table(stress)
        notes = PERF / f"run{run}.md"
        text = notes.read_text().strip() if notes.exists() else "{tables}"
        out += [
            text.replace("{tables}", tables)
            if "{tables}" in text
            else f"{text}\n\n{tables}",
            "",
        ]
    return "\n".join(out).strip()


def _at(steps: list[dict[str, str]], users: int, column: str) -> float | None:
    """The value at one load step, or None if the run did not reach it."""
    return next((float(s[column]) for s in steps if int(s["users"]) == users), None)


def _peak(steps: list[dict[str, str]], column: str) -> float | None:
    """The most a run handled in any step (no step had errors)."""
    return max((float(s[column]) for s in steps), default=None)


def milestones() -> list[dict[str, Any]]:
    """Each run's headline numbers, measured the same way every time.

    Peaks are the most a run handled at any load. Everything else is compared
    at one fixed load per traffic type, so each run faces the same work. Run 1
    never reached 100 writers, so its writes are the most it handled (at 50).
    """
    out = []
    for row in _read(PERF / "runs.csv"):
        run = int(row["run"])
        normal, heavy, writes = (_steps(run, p) for p in PROFILES)
        out.append(
            {
                "run": run,
                "title": row["label"].split(": ", 1)[1],
                "date": row["date"],
                "change": row["change"],
                "summary": row["summary"],
                "next": row["next"],
                "stress_peak_rps": _peak(_stress(run), "req_per_s"),
                "everyday_p95_ms": _at(normal, 50, "read_p95_ms"),
                "heavy_rps": _at(heavy, 25, "req_per_s"),
                "heavy_p95_ms": _at(heavy, 25, "read_p95_ms"),
                "write_eps": _at(writes, 100, "events_per_s")
                or _peak(writes, "events_per_s"),
                "write_p95_ms": _at(writes, 50, "write_p95_ms"),
            }
        )
    return out


def timeline_chart(points: list[dict[str, Any]]) -> None:
    """Four small panels, each run left to right."""
    # Throughput on top, latency below; latency at the same load in every run.
    panels = [
        ("stress_peak_rps", "All traffic at once: most req/s", "bar"),
        ("write_eps", "Writes: events/s at 100 writers", "bar"),
        ("heavy_p95_ms", "Heavy reads: p95 at 25 users (ms, log)", "log"),
        ("everyday_p95_ms", "Everyday mix: p95 at 50 users (ms)", "line"),
    ]
    runs = [int(p["run"]) for p in points]
    fig, axes = plt.subplots(2, 2, figsize=(10, 6))
    for ax, (key, title, kind) in zip(axes.flat, panels, strict=True):
        values = [float(p[key]) for p in points]
        if kind == "bar":
            ax.bar(runs, values, 0.6, color=COLORS[0], edgecolor="white")
        else:
            ax.plot(runs, values, color=COLORS[0], linewidth=2, marker="o", ms=6)
        if kind == "log":
            ax.set_yscale("log")
            ax.yaxis.set_minor_formatter(FuncFormatter(lambda *_: ""))
        elif kind == "line":
            ax.set_ylim(0, max(values) * 1.25)
        for i in (0, len(values) - 1):
            ax.annotate(
                f"{values[i]:,.0f}",
                (runs[i], values[i]),
                textcoords="offset points",
                xytext=(0, 6),
                ha="center",
                color=TEXT,
                fontsize=9,
            )
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,g}"))
        ax.set_title(title, color=TEXT, loc="left", fontsize=10)
        ax.set_xticks(runs, [f"Run {r}" for r in runs], fontsize=8)
        ax.margins(x=0.08, y=0.18)
        ax.grid(axis="y", color=GRID, linewidth=1)
        ax.set_axisbelow(True)
        ax.spines[["top", "right"]].set_visible(False)
        ax.spines[["left", "bottom"]].set_color(GRID)
        ax.tick_params(colors=MUTED)
    fig.tight_layout()
    fig.savefig(PERF / "timeline.png", dpi=150)
    plt.close(fig)


def main() -> None:
    """Redraw every chart and rewrite the generated part of the doc."""
    runs = _runs()
    for profile in PROFILES:
        chart(profile, runs)
    stress_chart(runs)
    points = milestones()
    timeline_chart(points)
    TIMELINE_JSON.write_text(json.dumps(points, indent=1) + "\n")
    doc = DOC.read_text()
    pattern = re.compile(re.escape(START) + ".*" + re.escape(END), re.S)
    body = (
        f"{START}\n<!-- Written by `make perf-report`; edit docs/perf/ instead. -->\n\n"
    )
    DOC.write_text(
        pattern.sub(lambda _: f"{body}{generated_section(runs)}\n\n{END}", doc)
    )


if __name__ == "__main__":
    main()
