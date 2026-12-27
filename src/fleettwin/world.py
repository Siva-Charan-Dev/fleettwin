"""Ground truth for one real operating day in one region.

Always real: which orders ran, where, and the routing distances and times.
Germany adds real time windows and truck starting points. India adds real booking times
and real door-to-door durations. Where a leg's actual duration was never recorded, it is the
routing time multiplied by the actual / planned ratio of a real leg of similar length.

Simulated: inspection failures and repairs, GPS pings, the message a driver sends when a
leg overruns, and the gaps listed per region in docs/DESIGN.md.

Draws are keyed by (seed, truck, order), so two policies that make the same decision
get the same outcome.
"""
import heapq
import math
import random
from dataclasses import dataclass

from .config import WorldConfig
from .events import Event
from .geo import CARTING, EMPTY, FTL, min_bucket, road
from .rules import REST, allowed, cleaning, elapsed


@dataclass
class DaySet:
    """Everything needed to simulate one region on one real day."""
    region: str
    day: int
    trucks: int
    net: dict
    orders: list[dict]
    pool: dict                       # length bucket -> real actual / planned ratios
    starts: list | None = None       # real truck positions, where the data has them


class World:
    def __init__(self, ds: DaySet, seed=0, cfg: WorldConfig = WorldConfig()):
        self.cfg, self.ds, self.net, self.rules, self.typical = cfg, ds, ds.net, ds.net["rules"], ds.net["typical"]
        self.seed = f"{ds.region}-{ds.day}-{seed}"
        r, fleet = self._rng("start"), random.Random(f"fleet-{ds.region}")
        self.orders = {o["id"]: o for o in ds.orders}
        self.trucks = []
        for k in range(ds.trucks):
            loc = ds.starts[k] if ds.starts else r.choice(ds.orders)["p"]     # else: where real departures cluster
            tr = dict(id=k, age=fleet.randint(0, 10), loc=loc, status="idle", order=None, seq=0, starts=0, token=0, leg=None,
                      duty=0.0, tank=None, since=0.0)
            if self.rules["clean"]:
                tr["adr"] = fleet.random() < cfg.adr_share
            self.trucks.append(tr)
        self.state = {i: "future" for i in self.orders}       # future / open / active / done
        self.queues = {k: [] for k in range(ds.trucks)}
        self.now, self._n, self.heap, self._oseq = 0.0, 0, [], 0
        self.empty_km = self.loaded_km = self.clean_fee = 0.0
        self.delivered: dict[int, float] = {}
        self.failures = 0
        for o in self.orders.values():
            self._push(o["created"], "create", o["id"])
        for t in self.trucks:
            self._push(0.0, "hello", t["id"])

    # -- plumbing ---------------------------------------------------------
    def _push(self, t, kind, *args):
        self._n += 1
        heapq.heappush(self.heap, (t, self._n, kind, args))

    def _ev(self, type_, tr=None, order=None, **data):
        if tr is None:
            self._oseq += 1
            src, seq, tid = "orders", self._oseq, None
        else:
            tr["seq"] += 1
            src, seq, tid = f"truck{tr['id']}", tr["seq"], tr["id"]
        return Event(f"{src}-{seq}", type_, self.now, seq, tid, order, data)

    @staticmethod
    def _at(tr) -> dict:
        return {k: tr[k] for k in ("loc", "age", "duty", "tank", "since", "adr") if k in tr}

    def _rng(self, *key):
        return random.Random("|".join(map(str, (self.seed, *key))))

    @property
    def done(self) -> bool:
        return len(self.delivered) == len(self.orders)

    # -- physics ----------------------------------------------------------
    def _start_leg(self, tr, kind, a, b, o):
        d, mins = road(self.net, a, b)
        r, extra = self._rng(tr["id"], o["id"], kind), 0.0
        if self.now - tr["since"] >= REST:                   # stood still long enough to count as a daily rest
            tr["duty"] = 0.0
        if kind == EMPTY:
            extra, fee = cleaning(self.rules, tr["tank"], o.get("product"))
            self.clean_fee += fee
        else:
            extra, mins = self.rules["service"], o["mins"]
        if kind != EMPTY and "total" in o:
            driven = o["total"]                              # what really happened to this shipment
        else:
            driven = mins * r.choice(self.ds.pool.get(min_bucket(mins)) or [self.typical[kind]])
        clock, duty = elapsed(self.rules, driven, tr["duty"])
        usual = elapsed(self.rules, mins * self.typical[kind], tr["duty"])[0] + extra
        total = clock + extra
        over = total - usual if total > 1.5 * usual + 20 else 0.0
        drive, at = total - over, r.uniform(0.2, 0.9)
        tr["leg"] = dict(a=a, b=b, start=self.now, drive=drive, delay=over, at=at, kind=kind, km=d, mins=mins, driven=driven, duty=duty, end=self.now + total)
        tr["status"], tr["order"] = "empty" if kind == EMPTY else "loaded", o["id"]
        tr["token"] += 1
        if over:
            self._push(self.now + at * drive, "delay", tr["id"], tr["token"], over * r.uniform(0.6, 1.2))
        self._push(self.now + total, "arrive", tr["id"], tr["token"])
        self._push(self.now + self.cfg.ping_every, "ping", tr["id"], tr["token"])
        return self._ev("leg_started", tr, o["id"], kind=kind, a=a, b=b, mins=mins, extra=extra, duty=tr["duty"])

    def _moved(self, g) -> float:
        el, stop = self.now - g["start"], g["at"] * g["drive"]
        return el if el <= stop else max(stop, el - g["delay"])

    def _pos(self, tr):
        g = tr["leg"]
        f = min(1.0, self._moved(g) / max(g["drive"], 1e-6))
        return [g["a"][i] + f * (g["b"][i] - g["a"][i]) for i in (0, 1)]

    # -- trouble injected from outside (live mode) --------------------------
    def break_down(self, k: int, minutes: float) -> list[Event]:
        """Truck k stands still for `minutes`. On the road it keeps its load and arrives later;
        in the yard its work can go to other trucks."""
        tr = self.trucks[k]
        if tr["status"] == "idle":
            tr["status"] = "repair"
            self.failures += 1
            self._push(self.now + minutes, "repaired", k)
            return [self._ev("inspection_failed", tr, None, est=minutes, **self._at(tr))]
        if tr["status"] not in ("empty", "loaded"):
            raise ValueError("this truck is already standing still")
        g, moved = tr["leg"], self._moved(tr["leg"])
        g["end"] += minutes
        # Rebase the leg so that the truck stops exactly here and arrives `minutes` later.
        g.update(start=self.now - moved, at=moved / max(g["drive"], 1e-6), delay=g["end"] - self.now - (g["drive"] - moved))
        tr["token"] += 1                       # cancels the old arrival
        self.failures += 1
        self._push(g["end"], "arrive", k, tr["token"])
        self._push(self.now + self.cfg.ping_every, "ping", k, tr["token"])
        return [self._ev("delay_reported", tr, tr["order"], est=minutes)]

    def add_order(self, p, d, ready: float, due: float) -> int:
        """A new order between any two places. Distances come from the region's fitted formula."""
        i, mins = max(self.orders, default=-1) + 1, road(self.net, p, d)[1]
        self.orders[i] = dict(id=i, p=p, d=d, ftl=True, created=self.now, ready=max(ready, self.now), due=due, mins=mins)
        self.state[i] = "future"
        self._push(self.now, "create", i)
        return i

    # -- execution --------------------------------------------------------
    def apply_plan(self, plan: dict) -> list[Event]:
        """Replace not-yet-started work. Orders already started are ignored, so a plan
        computed from a slightly stale state is safe to apply."""
        seen, q = set(), {}
        for k in self.queues:
            q[k] = []
            for o in plan.get(k, []):
                if self.state.get(o) == "open" and o not in seen and allowed(self.trucks[k], self.orders[o]):
                    seen.add(o)
                    q[k].append(o)
        self.queues = q
        return [e for tr in self.trucks for e in self._try_start(tr)]

    def _try_start(self, tr) -> list[Event]:
        q = self.queues[tr["id"]]
        if tr["status"] != "idle" or not q:
            return []
        o = self.orders[q[0]]
        # Leave just in time: committing early only throws away flexibility.
        prep = cleaning(self.rules, tr["tank"], o.get("product"))[0]
        depart = o["ready"] - road(self.net, tr["loc"], o["p"])[1] * self.rules["buffer"] - prep - 15
        if depart > self.now + 1e-6:
            self._push(depart, "wake", tr["id"])
            return []
        r = self._rng("inspect", tr["id"], tr["starts"])
        tr["starts"] += 1
        if r.random() < self.cfg.fail_base + self.cfg.fail_per_age * tr["age"]:
            dur = r.lognormvariate(math.log(150), 0.5)
            tr["status"] = "repair"
            self.failures += 1
            self._push(self.now + dur, "repaired", tr["id"])
            return [self._ev("inspection_failed", tr, None, est=dur * r.uniform(0.7, 1.3), **self._at(tr))]
        q.pop(0)
        self.state[o["id"]] = "active"
        return [self._ev("inspection_passed", tr, None, age=tr["age"]),
                self._start_leg(tr, EMPTY, tr["loc"], o["p"], o)]

    def step(self) -> list[Event]:
        """Advance to the next internal happening and return the events it emitted."""
        self.now, _, what, args = heapq.heappop(self.heap)
        if what == "create":
            o = self.orders[args[0]]
            self.state[o["id"]] = "open"
            # `total` stays hidden: the engine must never see how long the leg will take.
            return [self._ev("order_created", None, o["id"], **{k: o[k] for k in ("p", "d", "ftl", "ready", "due", "mins", "product") if k in o})]
        tr = self.trucks[args[0]]
        if what == "hello":
            return [self._ev("truck_available", tr, None, **self._at(tr))]
        if what == "wake":
            return self._try_start(tr)
        if what == "repaired":
            tr["status"] = "idle"
            return [self._ev("truck_repaired", tr, None, **self._at(tr))] + self._try_start(tr)
        if args[1] != tr["token"]:
            return []
        g, o = tr["leg"], self.orders[tr["order"]]
        if what == "ping":
            self._push(self.now + self.cfg.ping_every, "ping", tr["id"], tr["token"])
            return [self._ev("gps_ping", tr, o["id"], pos=self._pos(tr))]
        if what == "delay":
            return [self._ev("delay_reported", tr, o["id"], est=args[2])]
        if what == "loaded":
            return [self._start_leg(tr, FTL if o["ftl"] else CARTING, o["p"], o["d"], o)]
        # what == "arrive"
        tr["loc"], tr["duty"], tr["since"] = g["b"], g["duty"], self.now
        tr["token"] += 1
        out = [self._ev("leg_completed", tr, o["id"], kind=g["kind"], a=g["a"], b=g["b"], mins=g["mins"],
                        start=g["start"], minutes=g["driven"], duty=g["duty"])]
        if g["kind"] == EMPTY:
            self.empty_km += g["km"]
            tr["status"] = "waiting"
            self._push(max(self.now, o["ready"]), "loaded", tr["id"], tr["token"])
            return out
        self.loaded_km += g["km"]
        tr["tank"] = o.get("product")
        tr["status"], tr["order"] = "idle", None
        self.state[o["id"]] = "done"
        self.delivered[o["id"]] = self.now
        return out + [self._ev("order_delivered", tr, o["id"], **self._at(tr))] + self._try_start(tr)

    def kpis(self, w) -> dict:
        late = [max(0.0, t - self.orders[i]["due"]) for i, t in self.delivered.items()]
        n_late = sum(x > 0 for x in late)
        # Lateness no plan could avoid: the real leg itself was longer than the promise allowed.
        floor = [max(0.0, o["ready"] + o.get("total", elapsed(self.rules, o["mins"], 0.0)[0] + self.rules["service"]) - o["due"])
                 for o in self.orders.values()]
        return dict(orders=len(self.delivered), empty_km=self.empty_km, loaded_km=self.loaded_km,
                    empty_share=self.empty_km / max(1e-9, self.empty_km + self.loaded_km),
                    late_orders=n_late, late_min=sum(late), on_time=1 - n_late / max(1, len(late)),
                    unavoidable_late_min=sum(floor), avoidable_late_min=sum(late) - sum(floor),
                    best_on_time=1 - sum(x > 0 for x in floor) / max(1, len(floor)), failures=self.failures,
                    clean_fee=self.clean_fee, cost=self.clean_fee + w.empty_km * self.empty_km + w.late_min * sum(late) + w.late_order * n_late)
