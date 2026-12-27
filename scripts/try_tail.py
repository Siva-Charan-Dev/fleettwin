"""Does a measured tail for very late ships beat the engine's guessed one? 2025 only.

    python scripts/try_tail.py

check_forecast.py found ships beyond the engine's assumed worst case too often. Here the tail is measured on
the newest fifth of the training calls instead, in units of each ship's own forecast spread. The rule, set before the
first run: keep it only if booking cost in the second half of 2025 falls and the 95% interval stays below zero.
"""
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
import numpy as np  # noqa: E402

from check_forecast import share  # noqa: E402
from fleettwin import shipbench, ships  # noqa: E402
from fleettwin.booking import PORTS, U, Engine, knows_all, simulate, tanks  # noqa: E402
from try_features import QUARTERS, data  # noqa: E402

LOW, HIGH = (0.002, 0.02, 0.05), (0.95, 0.98, 0.99, 0.998)
GRID = np.array([0.0, *LOW, *ships.QS, *HIGH, 1.0])
SEEDS = range(4)


def spread(q):
    return np.maximum(1.0, q[..., 1] - q[..., 0]), np.maximum(1.0, q[..., 4] - q[..., 3])


def fitted(start):
    """A model for `start`, and how far beyond its 10% and 90% points the newest training calls fell."""
    calls, X, _, y = data()
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    m, new = ships.Learned().fit(X[fit], y[fit], None), fit[int(len(fit) * 0.8):]
    q = m.predict(X[new], None)
    lo, hi = spread(q)
    early, late = (q[:, 0] - y[new]) / lo, (y[new] - q[:, 4]) / hi
    return m, np.maximum(0, [early.max(), *(np.quantile(early, 1 - p) for p in LOW)]), np.maximum(0, [*(np.quantile(late, p) for p in HIGH), late.max()])


def points(q, early, late):
    lo, hi = spread(q)
    return np.maximum.accumulate(np.array([*(q[0] - early * lo), *q, *(q[4] + late * hi)]))


class Measured:
    def __init__(self, early, late):
        self.early, self.late = early, late

    def __call__(self, tank, now):
        if tank["arrival"] <= now:
            return np.array([tank["arrival"]])
        v = tank["eta"] + points(tank["q"], self.early, self.late)
        past = float(np.interp(now, v, GRID))
        return np.maximum(now + 15, np.interp(past + U * (1 - past), GRID, v))


def quarter(span):
    calls, X, _, y = data()
    m, early, late = fitted(span[0])
    use = [i for i, c in enumerate(calls) if span[0] * 1440 <= c["said"] < span[1] * 1440]
    return [dict(kind=calls[i]["kind"], week=int(calls[i]["said"] // 10080), y=float(y[i]), v=points(q, early, late)) for i, q in zip(use, m.predict(X[use], None))]


def booking(job):
    name, seed = job
    calls, X, _, y = data()
    start, end = shipbench.DEV
    m, early, late = fitted(start)
    use = [i for i, c in enumerate(calls) if start * 1440 <= c["said"] and c["eta"] < end * 1440 and c["kind"] == "container" and (c["port"], c["area"]) in PORTS]
    plan = {"today": Engine, "measured tail": lambda: Engine(see=Measured(early, late)), "knows arrival": lambda: Engine(see=knows_all)}[name]()
    return simulate(tanks([calls[i] for i in use], m.predict(X[use], None), shipbench.SLACK, seed), plan)


def main():
    plans = ("today", "measured tail", "knows arrival")
    jobs, booked, out = [(p, s) for p in plans for s in SEEDS], {p: [] for p in plans}, dict(tail={}, booking={})
    with ProcessPoolExecutor(min(6, os.cpu_count() or 1)) as ex:
        tails, bills = ex.map(quarter, QUARTERS), ex.map(booking, jobs)
        rows = [r for q in tails for r in q]
        for (p, _), r in zip(jobs, bills):
            booked[p] += r
    n = len(GRID)
    for g, s in (("all freight ships", rows), ("container ships", [r for r in rows if r["kind"] == "container"])):
        out["tail"][g] = {"before the 2% point (should be 2%)": share(s, lambda r: r["y"] < r["v"][2]), "after the 98% point (should be 2%)": share(s, lambda r: r["y"] > r["v"][n - 4]),
                          "after the 99.8% point (should be 0.2%)": share(s, lambda r: r["y"] > r["v"][n - 2])}
        print(g, *(f"\n  {k:40} {v}" for k, v in out["tail"][g].items()))
    for p, r in booked.items():
        out["booking"][p] = dict(cost=round(shipbench.mean(r), 1), late_pct=round(100 * float(np.mean([x["late_h"] > 0 for x in r])), 2),
                                 **{k: round(100 * v, 2) for k, v in shipbench.compare(r, booked["today"]).items()})
        print(p, out["booking"][p])
    Path("results/tail-2025.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
