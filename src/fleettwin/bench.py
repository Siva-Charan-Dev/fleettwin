"""Benchmark on unseen days. Every policy faces the same days, orders and luck, so
differences are paired by day and confidence intervals resample whole days."""
import os
import random
import time
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

from .config import CostWeights, EngineConfig
from .engine import Engine
from .policies import GreedyPolicy
from .regions import load_knowledge, load_region
from .runner import run_day
from .world import World

POLICIES = {"greedy": None, "insertion": "repair", "solver": "solve", "hedged": "hedge", "twin": "full"}
KEYS = ("orders", "empty_km", "loaded_km", "late_min", "late_orders", "avoidable_late_min", "failures", "clean_fee", "cost")


@lru_cache(4)
def context(region: str):
    r = load_region(region)
    return r, load_knowledge(r)


def one(job) -> dict:
    region, day, policy, seed, controller = job
    r, know = context(region)
    world = World(r.day(day), seed)
    if policy == "greedy":
        p = GreedyPolicy(r.net)
    else:
        p = Engine(know, EngineConfig(), action=POLICIES.get(policy) or "full", seed=day * 10 + seed, controller=controller)
    t = time.perf_counter()
    run_day(world, p)
    return dict(world.kpis(CostWeights()), region=region, day=day, policy=policy, seed=seed, wall=time.perf_counter() - t,
                latency=getattr(p, "latency", []), chosen=getattr(p, "chosen", {}), actions=getattr(p, "actions", {}), stream=p.state.stats)


def run(jobs, workers=None) -> list[dict]:
    for region in sorted({j[0] for j in jobs}):
        context(region)                               # build caches once, before the workers start
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    with ProcessPoolExecutor(workers or max(1, (os.cpu_count() or 2) - 2)) as ex:
        return list(ex.map(one, jobs))


def _ratio(rows, num, den):
    return sum(r[num] for r in rows) / max(1e-9, sum(r[den] for r in rows))


METRICS = {
    "empty_km_per_order": lambda rows: _ratio(rows, "empty_km", "orders"),
    "on_time": lambda rows: 1 - _ratio(rows, "late_orders", "orders"),
    "late_min_per_order": lambda rows: _ratio(rows, "late_min", "orders"),
    "cost_per_order": lambda rows: _ratio(rows, "cost", "orders"),
}


def summarise(rows, base="greedy", boots=2000) -> dict:
    """Per policy: totals, and change against `base` with a 95% interval over resampled days."""
    by: dict = {}
    for r in rows:
        by.setdefault(r["policy"], {}).setdefault(r["day"], []).append(r)
    days, rng, out = sorted(by[base]), random.Random(0), {}
    draws = [rng.choices(days, k=len(days)) for _ in range(boots)]
    for p, d in by.items():
        flat = [r for x in days for r in d[x]]
        lat = sorted(v for r in flat for v in r["latency"])
        res = {k: sum(r[k] for r in flat) for k in KEYS}
        res.update({m: f(flat) for m, f in METRICS.items()}, days=len(days), seeds=len(flat) // len(days))
        if lat:
            res.update(replans=len(lat), latency_p50=lat[len(lat) // 2], latency_p95=lat[int(len(lat) * 0.95)])
        for m, f in METRICS.items():
            if p == base:
                continue

            def diff(sample):
                a, b = f([r for x in sample for r in d[x]]), f([r for x in sample for r in by[base][x]])
                return a - b if m == "on_time" else a / max(1e-9, b) - 1

            ds = sorted(diff(s) for s in draws)
            res[m + "_change"] = dict(value=diff(days), low=ds[int(boots * 0.025)], high=ds[int(boots * 0.975)])
        out[p] = res
    return out


def table(summary, base="greedy") -> str:
    def ch(r, m, pts=False):
        c = r.get(m + "_change")
        return "" if c is None else f" ({100 * c['value']:+.0f}{' pts' if pts else '%'}, {100 * c['low']:+.0f} to {100 * c['high']:+.0f})"
    head = f"| Policy | Empty km / order | On time | Late min / order | Cost / order | Replan p50 / p95 |\n|---|---|---|---|---|---|\n"
    return head + "\n".join(
        f"| {p} | {r['empty_km_per_order']:.1f}{ch(r, 'empty_km_per_order')} | {100 * r['on_time']:.1f}%{ch(r, 'on_time', True)} | "
        f"{r['late_min_per_order']:.0f}{ch(r, 'late_min_per_order')} | {r['cost_per_order']:.0f}{ch(r, 'cost_per_order')} | "
        + (f"{r['latency_p50']:.2f} s / {r['latency_p95']:.2f} s |" if "latency_p50" in r else "instant |") for p, r in summary.items())
