"""Is the arrival forecast honest for every group of ships, and about the worst delays? 2025 only.

    python scripts/check_forecast.py

Each quarter of 2025 is forecast by the benchmark's model, trained on arrivals reported before it.
Set before the first run:
- About 10% of ships should come before the 80% range, and about 10% after it. A group (300 calls or
  more) is flagged if a side is at least 3 points off and its 99% interval (weeks resampled) excludes 10%.
- Beyond the range the engine assumes a tail: 2% later than its "98%" point, none later than its end.
- Groups are known when the forecast is made. "Ships that came late" is not such a group: judged
  after the fact, a perfect forecast would fail there too.
"""
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
import numpy as np  # noqa: E402

from fleettwin import shipbench, ships  # noqa: E402
from fleettwin.booking import PORTS, Engine, knows_all, simulate, tanks  # noqa: E402
from try_features import QUARTERS, data  # noqa: E402

BUCKETS = ["under 3 h", "3-6 h", "6-12 h", "12-24 h", "24-48 h", "48-96 h", "over 96 h"]


def quarter(job):
    n, (start, end) = job
    calls, X, _, y = data()
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    use = [i for i, c in enumerate(calls) if start * 1440 <= c["said"] < end * 1440]
    q = ships.Learned().fit(X[fit], y[fit], None).predict(X[use], None)
    return [dict(kind=calls[i]["kind"], port=calls[i]["port"], notice=BUCKETS[ships.lead_bucket(calls[i]["eta"] - calls[i]["said"])], quarter=f"Q{n + 1}",
                 week=int(calls[i]["said"] // 10080), y=float(y[i]), q=[float(v) for v in p]) for i, p in zip(use, q)]


def share(rows, test, boots=2000):
    """Share of calls that meet `test`, with a 99% interval."""
    weeks = {}
    for r in rows:
        w = weeks.setdefault(r["week"], [0, 0])
        w[0], w[1] = w[0] + test(r), w[1] + 1
    v, rng = np.array(list(weeks.values()), float), np.random.default_rng(0)
    s = v[rng.integers(len(v), size=(boots, len(v)))].sum(1)
    lo, hi = np.quantile(s[:, 0] / s[:, 1], (0.005, 0.995))
    return [round(100 * float(x), 1) for x in (v[:, 0].sum() / v[:, 1].sum(), lo, hi)]


def tail(q):
    """The engine's own guess beyond the forecast (booking.futures): earliest, 98% point, latest."""
    lo, hi = max(1.0, q[1] - q[0]), max(1.0, q[4] - q[3])
    return q[0] - 1.5 * lo, q[4] + 1.5 * hi, q[4] + 5 * hi


def coverage(rows):
    out = {}
    for by in ("kind", "port", "notice", "quarter"):
        for g in sorted({r[by] for r in rows}, key=lambda g: BUCKETS.index(g) if g in BUCKETS else g):
            s = [r for r in rows if r[by] == g]
            if len(s) < 300:
                continue
            early, late = share(s, lambda r: r["y"] < r["q"][0]), share(s, lambda r: r["y"] > r["q"][4])
            off = [name for name, v in (("early", early), ("late", late)) if abs(v[0] - 10) >= 3 and not v[1] <= 10 <= v[2]]
            out[f"{by}: {g}"] = dict(calls=len(s), before=early, after=late, flagged=off)
    return out


def extremes(rows):
    late = sorted((r["y"] for r in rows), reverse=True)
    return {"before the earliest (should be 0%)": share(rows, lambda r: r["y"] < tail(r["q"])[0]),
            "after the 98% point (should be 2%)": share(rows, lambda r: r["y"] > tail(r["q"])[1]),
            "after the latest (should be 0%)": share(rows, lambda r: r["y"] > tail(r["q"])[2]),
            "hours late, 95% / 98% / 99% / most": [round(float(x) / 60, 1) for x in (*np.quantile(late, (0.95, 0.98, 0.99)), late[0])]}


def cost(job):
    """Booking cost by how late the ship was, second half of 2025, against knowing every arrival."""
    name, seed = job
    calls, X, _, y = data()
    start, end = shipbench.DEV
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    use = [i for i, c in enumerate(calls) if start * 1440 <= c["said"] and c["eta"] < end * 1440 and c["kind"] == "container" and (c["port"], c["area"]) in PORTS]
    q = ships.Learned().fit(X[fit], y[fit], None).predict(X[use], None)
    err = {calls[i]["id"]: float(y[i]) / 60 for i in use}
    rows = simulate(tanks([calls[i] for i in use], q, shipbench.SLACK, seed), Engine(see=knows_all) if name == "knows arrival" else Engine())
    return name, [(err[r["ship"]], r["cost"]) for r in rows]


def main():
    with ProcessPoolExecutor(min(6, os.cpu_count() or 1)) as ex:
        a, b = ex.map(quarter, enumerate(QUARTERS)), ex.map(cost, [(p, s) for p in ("engine", "knows arrival") for s in range(3)])
        rows, bills = [r for q in a for r in q], {}
        for name, r in b:
            bills.setdefault(name, []).extend(r)
    out = {}
    for g, s in (("all freight ships", rows), ("container ships", [r for r in rows if r["kind"] == "container"])):
        out[g] = dict(calls=len(s), before=share(s, lambda r: r["y"] < r["q"][0]), after=share(s, lambda r: r["y"] > r["q"][4]), groups=coverage(s), extremes=extremes(s))
        print(f"\n{g} ({len(s):,} calls): before the range {out[g]['before']}, after it {out[g]['after']}")
        for k, v in out[g]["groups"].items():
            print(f"  {k:20} {v['calls']:6,}  before {v['before'][0]:5.1f}% ({v['before'][1]:.1f}-{v['before'][2]:.1f})  after {v['after'][0]:5.1f}% ({v['after'][1]:.1f}-{v['after'][2]:.1f})  {'FLAG ' + ', '.join(v['flagged']) if v['flagged'] else ''}")
        for k, v in out[g]["extremes"].items():
            print(f"  {k:36} {v}")
    out["cost by delay"] = {}
    print("\nbooking cost per tank, second half of 2025 (three seeds)")
    for name, lo, hi in (("over 1 h early", -99, -1), ("within 1 h", -1, 1), ("1-3 h late", 1, 3), ("3-6 h late", 3, 6), ("over 6 h late", 6, 99)):
        e, k = ([c for x, c in bills[p] if lo <= x < hi] for p in ("engine", "knows arrival"))
        gap = (sum(e) - sum(k)) / (sum(c for _, c in bills["engine"]) - sum(c for _, c in bills["knows arrival"]))
        out["cost by delay"][name] = dict(tanks=len(e), engine=round(float(np.mean(e)), 1), knows_arrival=round(float(np.mean(k)), 1), share_of_gap=round(gap, 3))
        print(f"  {name:16} {len(e):5} tanks  engine {np.mean(e):6.1f}  knows arrival {np.mean(k):6.1f}  share of the gap {gap:5.0%}")
    Path("results/forecast-checks-2025.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
