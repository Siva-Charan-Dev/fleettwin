"""Booking benchmark on real container ship arrivals of 2026, after choosing everything on 2025."""
import math
import os
import random
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

import numpy as np

from . import ships
from .booking import HAULIERS, PORTS, Engine, Rule, cheaper, knows_all, simulate, tanks, trusts_eta

DEV = (547.0, 731.0)                     # second half of 2025: choose the rule's margin here
TEST = (731.0, 1080.0)                   # 2026, up to mid December so that every call is finished
MARGINS = (0, 2, 3, 4, 5, 6, 7, 8, 9, 12, 18)
TERMS = {"as assumed": HAULIERS, "waiting costs half": cheaper(HAULIERS, wait_hour=lambda x: x / 2, wasted=lambda x: x / 2),
         "waiting costs double": cheaper(HAULIERS, wait_hour=lambda x: 2 * x, wasted=lambda x: min(1.0, 1.6 * x)),
         "scarce trucks": cheaper(HAULIERS, trucks=lambda n: max(1, n - 1)), "free changes": cheaper(HAULIERS, change=lambda x: 0.0),
         "expensive changes": cheaper(HAULIERS, change=lambda x: 2 * x)}


@lru_cache(4)
def period(start, end):
    """Container calls announced in the period, with forecasts from a model that only saw arrivals reported before it."""
    calls, _ = ships.load()
    X, y = ships.features(calls), np.array([c["error"] for c in calls])
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    use = [i for i, c in enumerate(calls) if start * 1440 <= c["said"] and c["eta"] < end * 1440 and c["kind"] == "container" and (c["port"], c["area"]) in PORTS]
    A, B = [calls[i] for i in fit], [calls[i] for i in use]
    return B, {m.name: m.fit(X[fit], y[fit], A).predict(X[use], B) for m in (ships.Learned(), ships.LeadTable())}


def forecast_scores(start=TEST[0]) -> dict:
    """How good the arrival forecasts are, on all freight ships announced after `start`."""
    calls, dropped = ships.load()
    X, y = ships.features(calls), np.array([c["error"] for c in calls])
    fit = [i for i, c in enumerate(calls) if c["known"] < start * 1440]
    use = [i for i, c in enumerate(calls) if c["said"] >= start * 1440]
    A, B, kind, out = [calls[i] for i in fit], [calls[i] for i in use], np.array([calls[i]["kind"] for i in use]), {}
    for m in (ships.TrustEta(), ships.LeadTable(), ships.Learned()):
        q = m.fit(X[fit], y[fit], A).predict(X[use], B)
        out[m.name] = {g: dict(calls=int(s.sum()), pinball=float(np.mean([ships.pinball(y[use][s], q[s, i], l) for i, l in enumerate(ships.QS)])),
                               median_error=float(np.median(np.abs(y[use][s] - q[s, 2]))), mean_error=float(np.abs(y[use][s] - q[s, 2]).mean()),
                               inside_80=float(((y[use][s] >= q[s, 0]) & (y[use][s] <= q[s, 4])).mean()))
                       for g, s in (("all freight ships", kind != ""), ("container ships", kind == "container"))}
    return dict(train=len(fit), test=len(use), dropped=dropped, models=out)


def one(job) -> list[dict]:
    span, policy, terms, seed, slack = job
    calls, q = period(*span)
    h = TERMS[terms]
    planner = {"engine": lambda: Engine(h), "table": lambda: Engine(h), "trusts ETA": lambda: Engine(h, trusts_eta), "knows arrival": lambda: Engine(h, knows_all),
               "after arrival": lambda: Rule(None, h)}.get(policy, lambda: Rule(60.0 * float(policy), h))()
    return simulate(tanks(calls, q["table by notice" if policy == "table" else "learned model"], slack, seed), planner)


def run(jobs, workers=8) -> dict:
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    with ProcessPoolExecutor(workers) as ex:
        return dict(zip(jobs, ex.map(one, jobs)))


def mean(rows, k="cost") -> float:
    return sum(r[k] for r in rows) / len(rows)


def compare(rows, base, boots=2000) -> dict:
    """Cost change against `base`, resampling whole weeks because ships in one storm are late together."""
    weeks: dict = {}
    for a, b in zip(rows, base):
        w = weeks.setdefault(int(a["eta"] // 10080), [0.0, 0.0])
        w[0], w[1] = w[0] + a["cost"], w[1] + b["cost"]
    v, rng = list(weeks.values()), random.Random(0)
    f = lambda s: sum(x[0] for x in s) / sum(x[1] for x in s) - 1
    d = sorted(f(rng.choices(v, k=len(v))) for _ in range(boots))
    return dict(value=f(v), low=d[int(0.025 * boots)], high=d[int(0.975 * boots)])


def summary(rows) -> dict:
    out = {k: mean(rows, k) for k in ("cost", "price", "waiting", "wasted", "changes", "late", "bookings")}
    return dict(out, tanks=len(rows), ships=len({r["ship"] for r in rows}), on_time=1 - sum(r["late"] > 0 for r in rows) / len(rows),
                haulier={h.name: sum(r["haulier"] == h.name for r in rows) / len(rows) for h in HAULIERS})


def tune(terms="as assumed", slack=(4.0, 36.0), seeds=1) -> list[tuple]:
    return [(DEV, str(m), terms, s, slack) for m in MARGINS for s in range(seeds)]


# Chosen on the second half of 2025 with `tune`: the margin (hours) at which the simple rule is cheapest.
SLACK, SLOTS = (4.0, 36.0), {"tight delivery slots": (2.0, 16.0), "loose delivery slots": (12.0, 72.0)}
BEST_MARGIN = {**{k: "6" for k in TERMS}, "free changes": "3", "tight delivery slots": "2", "loose delivery slots": "12"}
POLICIES = ("trusts ETA", "after arrival", "table", "engine", "knows arrival")


def test(workers=8, seeds=3) -> dict:
    """The one run on 2026. Every plan faces the same ships, tanks, slots and driving times."""
    main = [(TEST, p, "as assumed", s, SLACK) for p in (*POLICIES, "0", BEST_MARGIN["as assumed"]) for s in range(seeds)]
    side = [(TEST, p, k, 0, SLACK) for k in TERMS if k != "as assumed" for p in ("engine", BEST_MARGIN[k])]
    side += [(TEST, p, "as assumed", 0, sl) for k, sl in SLOTS.items() for p in ("engine", BEST_MARGIN[k])]
    period(*TEST)
    got = run(main + side, workers)
    rows = {p: [r for s in range(seeds) for r in got[TEST, p, "as assumed", s, SLACK]] for p in (*POLICIES, "0", "6")}
    names = {"0": "rule, no margin", "6": "best simple rule", "table": "engine, simple forecast", "trusts ETA": "engine, trusts ETA", "knows arrival": "engine, knows arrival"}
    out = {names.get(p, p): dict(summary(v), vs_rule=None if p == "6" else compare(v, rows["6"])) for p, v in rows.items()}
    checks = {k: compare(got[TEST, "engine", k, 0, SLACK], got[TEST, BEST_MARGIN[k], k, 0, SLACK]) for k in TERMS if k != "as assumed"}
    checks |= {k: compare(got[TEST, "engine", "as assumed", 0, sl], got[TEST, BEST_MARGIN[k], "as assumed", 0, sl]) for k, sl in SLOTS.items()}
    return dict(policies=out, engine_vs_rule_when=checks, forecast=forecast_scores(), hauliers=[vars(h) for h in HAULIERS], margins=BEST_MARGIN)
