"""Does data we already have, but do not use, improve the arrival forecast? Tested on 2025 only.

    python scripts/try_features.py

Each quarter of 2025 is forecast by models that saw only arrivals reported before it. The rule, set
before the first run: keep a change only if the pinball loss on container ships falls and the 95%
interval (whole weeks resampled) stays below zero. 2026 is not looked at.
"""
import bisect
import csv
import gzip
import io
import json
import os
import random
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
import numpy as np  # noqa: E402

from fleettwin import shipbench, ships  # noqa: E402
from fleettwin.booking import PORTS, Engine, knows_all, simulate, tanks  # noqa: E402

QUARTERS = [(366 + a, 366 + b) for a, b in ((0, 90), (90, 181), (181, 273), (273, 365))]
GROUPS = {"previous port": ["route"], "busy port": ["busy"], "recent delays": ["recent"], "all three": ["route", "busy", "recent"]}
VARIANTS = {"today's model": ([], False), **{k: (v, False) for k, v in GROUPS.items()}, "newest calls too": ([], True), "everything": (GROUPS["all three"], True),
            "both that passed": (["route"], True)}      # added after the first run: the two changes that met the rule


def extra(calls) -> dict[str, np.ndarray]:
    """New columns, using only what was reported when the ETA was announced."""
    with gzip.open(ships.RAW) as f:
        left = {int(r["portCallId"]): ships.minutes(r["atd"]) for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf8")) if r["atd"]}
    queue, i = sorted(calls, key=lambda c: c["known"]), 0
    route, total, last, port, inport, coming = {}, [0, 0.0, 0.0], {}, {}, {}, {}
    out = dict(route=[], busy=[], recent=[])
    for c in calls:
        now = c["said"]
        while i < len(queue) and queue[i]["known"] < now:
            p, i = queue[i], i + 1
            e = max(-720.0, min(720.0, p["error"]))
            for s in (route.setdefault((p["prev"], p["port"]), [0, 0.0, 0.0]), total):
                s[0], s[1], s[2] = s[0] + 1, s[1] + e, s[2] + abs(e)
            last[p["ship"]] = (e, left.get(p["id"], p["ata"]))
            port.setdefault(p["port"], []).append((p["known"], e))
            port.setdefault("all", []).append((p["known"], e))
            inport.setdefault(p["port"], []).append((left.get(p["id"], p["ata"] + 1440), p["ata"]))
        n, m, a = route.get((c["prev"], c["port"]), (0, 0.0, 0.0))
        mean, dev = total[1] / max(1, total[0]), total[2] / max(1, total[0])
        out["route"].append([(m + 8 * mean) / (n + 8), (a + 8 * dev) / (n + 8)])
        here = inport[c["port"]] = [x for x in inport.get(c["port"], []) if x[0] > now]
        due = coming.setdefault(c["port"], [])
        out["busy"].append([len(here), bisect.bisect(due, c["eta"] + 360) - bisect.bisect(due, c["eta"] - 360)])
        bisect.insort(due, c["eta"])
        row = [*last.get(c["ship"], (np.nan, np.nan))]
        row[1] = (now - row[1]) / 1440
        for key in (c["port"], "all"):
            v = port.get(key, [])
            v = [e for _, e in v[bisect.bisect(v, (now - 2 * 1440, -1e9)):]]
            row += [(sum(v) + 3 * mean) / (len(v) + 3), (sum(map(abs, v)) + 3 * dev) / (len(v) + 3)]
        out["recent"].append(row)
    return {k: np.array(v, dtype=float) for k, v in out.items()}


class Refit(ships.Learned):
    """Same shift as before, but the models are then trained on every call, the newest ones too."""

    def fit(self, X, y, calls):
        super().fit(X, y, calls)
        self.models = [type(m)(**m.get_params()).fit(X, y) for m in self.models]
        return self


@lru_cache(1)
def data():
    calls = [c for c in ships.load()[0] if c["said"] < ships.TEST_FROM * 1440 and c["known"] < ships.TEST_FROM * 1440]
    return calls, ships.features(calls), extra(calls), np.array([c["error"] for c in calls])


def one(job):
    name, (start, end) = job
    calls, X, more, y = data()
    groups, refit = VARIANTS[name]
    X = np.column_stack([X, *(more[g] for g in groups)])
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    use = [i for i, c in enumerate(calls) if start * 1440 <= c["said"] < end * 1440]
    q = (Refit if refit else ships.Learned)().fit(X[fit], y[fit], None).predict(X[use], None)
    d = y[use][:, None] - q
    lv = np.array(ships.QS)
    loss = np.maximum(lv * d, (lv - 1) * d).mean(axis=1)
    inside = (d[:, 0] >= 0) & (d[:, 4] <= 0)
    return name, [(calls[i]["kind"], int(calls[i]["said"] // 10080), float(a), bool(b)) for i, a, b in zip(use, loss, inside)]


def booking(job):
    """Does the better forecast also book better? Second half of 2025, where the engine was tuned."""
    name, seed = job
    calls, X, more, y = data()
    start, end = shipbench.DEV
    groups, refit = VARIANTS.get(name, ([], False))
    X = np.column_stack([X, *(more[g] for g in groups)])
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    use = [i for i, c in enumerate(calls) if start * 1440 <= c["said"] and c["eta"] < end * 1440 and c["kind"] == "container" and (c["port"], c["area"]) in PORTS]
    q = (Refit if refit else ships.Learned)().fit(X[fit], y[fit], None).predict(X[use], None)
    plan = Engine(see=knows_all) if name == "knows arrival" else Engine()
    return simulate(tanks([calls[i] for i in use], q, shipbench.SLACK, seed), plan)


def change(new, old, boots=2000):
    weeks = {}
    for a, b in zip(new, old):
        w = weeks.setdefault(a[1], [0.0, 0.0])
        w[0], w[1] = w[0] + a[2], w[1] + b[2]
    v, rng = list(weeks.values()), random.Random(0)
    f = lambda s: 100 * (sum(x[0] for x in s) / sum(x[1] for x in s) - 1)
    d = sorted(f(rng.choices(v, k=len(v))) for _ in range(boots))
    return [round(f(v), 2), round(d[int(0.025 * boots)], 2), round(d[int(0.975 * boots)], 2)]


def main():
    rows = {k: [] for k in VARIANTS}
    with ProcessPoolExecutor(min(6, os.cpu_count() or 1)) as ex:
        for name, r in ex.map(one, [(v, q) for v in VARIANTS for q in QUARTERS]):
            rows[name] += r
        plans, seeds = ("today's model", "both that passed", "knows arrival"), range(3)
        jobs = [(p, s) for p in plans for s in seeds]
        booked = {p: [] for p in plans}
        for (p, _), r in zip(jobs, ex.map(booking, jobs)):
            booked[p] += r
    out = {}
    for g in ("container ships", "all freight ships"):
        pick = {k: [r for r in v if g[0] == "a" or r[0] == "container"] for k, v in rows.items()}
        base = pick["today's model"]
        out[g] = {k: dict(calls=len(v), pinball=round(sum(r[2] for r in v) / len(v), 3), inside_80=round(sum(r[3] for r in v) / len(v), 3),
                          change_pct=change(v, base)) for k, v in pick.items()}
        print(f"\n{g} ({len(base):,} calls)")
        for k, s in out[g].items():
            print(f"  {k:18} loss {s['pinball']:6.2f} min   {s['change_pct'][0]:+.1f}% ({s['change_pct'][1]:+.1f} to {s['change_pct'][2]:+.1f})   in the 80% range {s['inside_80']:.0%}")
    out["booking"] = {p: dict(cost=round(shipbench.mean(r), 1), **{k: round(100 * v, 2) for k, v in shipbench.compare(r, booked[plans[0]]).items()}) for p, r in booked.items()}
    print("\nbooking cost per tank, second half of 2025")
    for p, b in out["booking"].items():
        print(f"  {p:18} {b['cost']:6.1f}   {b['value']:+.2f}% ({b['low']:+.2f} to {b['high']:+.2f})")
    Path("results/unused-data-2025.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
