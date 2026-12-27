"""A tiny made-up region for tests and cluster smoke checks. Never used for reported results."""
import random

from .config import EngineConfig
from .engine import Knowledge
from .eta import CLASSES
from .geo import HOUR_BUCKETS, MIN_BUCKETS, crow
from .state import FleetState
from .world import DaySet


class FlatEta:
    """Same interface as EtaModel, with one spread everywhere."""
    version = "sample"

    def served(self):
        return dict(table=[0.85, 0.93, 1.0, 1.15, 1.4] * (3 * HOUR_BUCKETS * MIN_BUCKETS * CLASSES * CLASSES), src={}, dst={})


def region(seed=0, orders=14, trucks=4, tanker=False) -> tuple[Knowledge, DaySet]:
    r = random.Random(seed)
    cities = {"HAM": (53.55, 9.99), "RTM": (51.92, 4.48), "ANR": (51.22, 4.40), "CGN": (50.94, 6.96), "FRA": (50.11, 8.68), "LYS": (45.76, 4.84), "MIL": (45.46, 9.19)}
    places = {c: [*p, c] for c, p in cities.items()}
    pairs = {a + ">" + b: [round(1.3 * crow(places[a], places[b]), 1), round(1.3 * crow(places[a], places[b]) * 60 / 65)] for a in cities for b in cities if a != b}
    clean = dict(minutes=90.0, fee=60.0) if tanker else None
    net = dict(pairs=pairs, fit=[0.26, 1.0, -0.08, 1.0], places=places, typical=[1.0, 1.0, 1.0], rules=dict(hos=True, service=30.0, buffer=1.3, clean=clean))
    book = []
    for i in range(orders):
        a, b = r.sample(sorted(cities), 2)
        made = 0.0 if r.random() < 0.6 else r.uniform(200, 700)
        ready, mins = max(made + 30, r.uniform(360, 900)), pairs[a + ">" + b][1]
        o = dict(id=i, p=places[a], d=places[b], ftl=True, created=made, ready=ready, mins=mins, due=ready + mins * 1.3 + r.uniform(120, 1200))
        if tanker:
            o["product"] = r.randrange(4)
        book.append(o)
    risk = dict(fail=[0.02, 0.03, 0.05], mu=5.0, sd=0.5)
    demand = dict(rate=[0.005] * HOUR_BUCKETS, templates=[[o["p"], o["d"], True, 60.0, o["due"] - o["ready"], o.get("product")] for o in book[:4]])
    day = DaySet("sample", seed, trucks, net, book, {b: [0.9, 1.0, 1.0, 1.1, 1.3, 2.2] for b in range(MIN_BUCKETS)}, [places[r.choice(sorted(cities))] for _ in range(trucks)])
    return Knowledge(FlatEta(), net, risk, demand), day


def snapshot(seed=0, **kw) -> dict:
    """The input of one decision at midnight, every early order booked."""
    from .engine import snapshot as snap
    from .events import Event
    know, day = region(seed, **kw)
    s = FleetState(day.net["typical"])
    for k, loc in enumerate(day.starts):
        s.apply(Event(f"t{k}", "truck_available", 0.0, 1, k, None, dict(loc=loc, age=k, duty=0.0, tank=None, since=0.0)))
    for o in day.orders:
        s.apply(Event(f"o{o['id']}", "order_created", 0.0, o["id"], None, o["id"], {k: v for k, v in o.items() if k not in ("id", "created")}))
    return snap(s, know, {}, 0.0, EngineConfig())
