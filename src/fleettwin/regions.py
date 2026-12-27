"""Region adapters. The engine only ever sees a `Region`; adding a country means adding a loader here."""
import os
import pickle
import random
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import germany, india
from .config import BookingConfig, WorldConfig
from .engine import Knowledge
from .eta import EtaModel
from .geo import CARTING, EMPTY, FTL, fit_network, min_bucket
from .policies import GreedyPolicy
from .rules import PRODUCT_MIX, elapsed
from .runner import run_day
from .world import DaySet, World

INDIA_FLEETS = {"Karnataka": 65, "Maharashtra": 60, "Tamil Nadu": 45}   # tuned on training days only
TANK = dict(minutes=90.0, fee=60.0)                                    # simulated
REGIONS = ["germany", *(f"india/{s}" for s in INDIA_FLEETS)]


@dataclass
class Region:
    name: str
    net: dict
    train_days: list
    test_days: list
    eta_legs: list                          # time-ordered legs the ETA model may train on
    day: Callable[[int], DaySet] = field(repr=False)


def _ratio_pool(legs) -> dict:
    pool: dict = {}
    for g in legs:
        pool.setdefault(min_bucket(g["mins"]), []).append(g["drive"] / g["mins"])
    return pool


def _india(state: str, ds: india.Dataset) -> Region:
    legs = ds.region(state)
    train = [g for g in legs if g["start"] < india.TEST_DAY * 1440]
    typical = [statistics.median(g["drive"] / g["mins"] for g in train),
               *(statistics.median(g["total"] / g["mins"] for g in train if g["ftl"] == f) for f in (False, True))]
    net = fit_network(legs, ds.pos, dict(hos=False, service=0.0, buffer=2.8, clean=None), typical)
    pools = [_ratio_pool([g for g in legs if (g["start"] >= india.TEST_DAY * 1440) == late]) for late in (False, True)]
    cfg = WorldConfig()

    def day(d):
        orders = []
        for g in legs:
            if d * 1440 <= g["start"] < (d + 1) * 1440:
                i, ready = len(orders), g["start"] - d * 1440
                slack = random.Random(f"india-{state}-{d}-0|due|{i}").uniform(cfg.slack_min, cfg.slack_max)
                orders.append(dict(id=i, p=net["places"][g["a"]], d=net["places"][g["b"]], ftl=g["ftl"], ready=ready,
                                   created=max(0.0, g["created"] - d * 1440), mins=g["mins"], total=g["total"],
                                   due=ready + g["mins"] * typical[FTL if g["ftl"] else CARTING] + slack))
        return DaySet(f"india-{state}", d, INDIA_FLEETS[state], net, orders, pools[d >= india.TEST_DAY])

    return Region(f"india/{state}", net, list(india.TRAIN_DAYS), list(india.TEST_DAYS), ds.train, day)


def _transfer(legs, base) -> list[dict]:
    """Real relative travel-time spread, stripped of everything specific to India: the median of
    each length class is divided out, and place and time of day are dropped."""
    out = []
    for g in legs:
        actual = g["drive"] / base[min_bucket(g["mins"])]
        out.append(dict(a="", b="", ftl=len(out) % 2 == 0, start=0.0, mins=g["mins"], drive=actual, total=actual))
    return out


def _germany(ds: india.Dataset, tanker=False) -> Region:
    trips = germany.read_trips()
    pos = germany.positions(trips)
    rules = dict(hos=True, service=30.0, buffer=1.3, clean=TANK if tanker else None)
    net = fit_network(trips, pos, rules, [1.0, 1.0, 1.0])
    base = {b: statistics.median(v) for b, v in _ratio_pool(ds.train).items()}
    train, test = _transfer(ds.train, base), _transfer(ds.test, base)
    pools = [_ratio_pool(train), _ratio_pool(test)]
    book = BookingConfig()
    home = Counter(g["a"] for g in trips if g["day"] < germany.TEST_DAYS[0]).most_common(1)[0][0]     # for a truck's first day

    def day(d):
        todays, drops = germany.day_trips(trips, d), germany.last_drops(trips, d)
        trucks = sorted({g["truck"] for g in todays})
        orders, r = [], random.Random(f"germany-{d}-booking")
        for g in todays:
            # Booking times are not in the export: some orders are known at midnight, the rest come in during the day.
            latest = g["due"] - 1.5 * elapsed(rules, g["mins"], 0.0)[0] - rules["service"] - 60
            created = min(r.uniform(*book.window), latest) if r.random() < book.same_day else 0.0
            created = max(0.0, created)
            o = dict(id=len(orders), p=net["places"][g["a"]], d=net["places"][g["b"]], ftl=True, created=created, mins=g["mins"],
                     ready=max(g["ready"], created + book.notice) if created else g["ready"], due=g["due"], planner=trucks.index(g["truck"]))
            if tanker:
                o["product"] = r.choices(range(len(PRODUCT_MIX)), PRODUCT_MIX)[0]
            orders.append(o)
        return DaySet("germany", d, len(trucks), net, orders, pools[d >= germany.TEST_DAYS[0]],
                      starts=[net["places"][drops.get(k, home)] for k in trucks])

    size = {d: len(germany.day_trips(trips, d)) for d in range(1, 129)}
    days = [[d for d in part if size[d] >= germany.MIN_TRIPS] for part in (germany.TRAIN_DAYS, germany.TEST_DAYS)]
    return Region("germany/tanker" if tanker else "germany", net, *days, train, day)


def load_region(name: str, ds=None) -> Region:
    ds = ds or india.load()
    if name.startswith("germany"):
        return _germany(ds, tanker=name.endswith("tanker"))
    return _india(name.split("/", 1)[1], ds)


def load_knowledge(region: Region | str, cache=None) -> Knowledge:
    """What the engine may know: training-period travel times, plus failure rates and demand
    seen while replaying training days. The cached pickle is this project's own output. Given a
    name and an existing cache, no raw data is needed, which is how the container runs."""
    name = region if isinstance(region, str) else region.name
    p = Path(cache or os.getenv("ARTIFACTS", "artifacts")) / f"knowledge-{name.replace('/', '-').replace(' ', '-')}.pkl"
    if not p.exists():
        region, states = load_region(name) if isinstance(region, str) else region, []
        for d in region.train_days:
            pol = GreedyPolicy(region.net)
            run_day(World(region.day(d)), pol)
            states.append(pol.state)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(pickle.dumps(Knowledge.learn(EtaModel(region.eta_legs), region.net, states)))
    return pickle.loads(p.read_bytes())
