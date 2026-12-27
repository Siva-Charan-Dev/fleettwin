"""Which haulier to book for a tank container on a ship at sea, for when, and when to change it.

The company owns the tanks and a few trucks. Most trips are bought from outside hauliers with
different prices, notice periods and penalties. Booking early is cheap but risks paying for a truck that waits for a late
ship. Booking after arrival is safe but only the expensive haulier can come at short notice.

Real: the ships, their announced and actual arrivals, and the moment of each announcement.
Simulated: the tanks on board, customers, delivery slots, driving times and all haulier terms.
Times are minutes since 2024-01-01 UTC.
"""
import math
import random
from dataclasses import dataclass, replace

import numpy as np
from scipy.optimize import linear_sum_assignment

from .eta import QS
from .geo import crow

HOUR, DAY = 60.0, 1440.0
HANDLING = 180.0                     # from arrival until the tank can be collected
PLENTY = 20                          # a haulier with this many trucks a day is never sold out
HORIZON = 72 * HOUR                  # planning starts this long before the announced arrival
LATE_HOUR, LATE_ONCE = 40.0, 150.0   # cost of a late delivery: per hour, and once
GRID = np.array([0.0, *QS, 0.98, 1.0])
U = (np.arange(24) + 0.5) / 24       # equally likely futures of one ship
DRIVE = np.array([0.95, 1.05, 1.3])  # equally likely driving times, relative to the planned one

PORTS = {("FIHEL", "VUOS"): (60.210, 25.190, "Helsinki Vuosaari"), ("FIKTK", "MUSKO"): (60.432, 26.890, "Kotka Mussalo"),
         ("FIRAU", "BG"): (61.128, 21.460, "Rauma")}
CITIES = {"Espoo": (60.21, 24.66), "Tampere": (61.50, 23.76), "Porvoo": (60.39, 25.66), "Oulu": (65.01, 25.47), "Turku": (60.45, 22.27),
          "Jyväskylä": (62.24, 25.75), "Lahti": (60.98, 25.66), "Pori": (61.49, 21.80), "Kouvola": (60.87, 26.70), "Kokkola": (63.84, 23.13),
          "Lappeenranta": (61.06, 28.19), "Hämeenlinna": (61.00, 24.46), "Vaasa": (63.10, 21.62), "Imatra": (61.19, 28.77)}


@dataclass(frozen=True)
class Haulier:
    name: str
    fixed: float                     # price = fixed + per_km * km
    per_km: float
    notice: float                    # minutes between booking and pickup
    window: float                    # changing or cancelling is free until this long before pickup...
    change: float                    # ...and costs this much afterwards
    trucks: int                      # per port and day
    free_wait: float = 60.0
    wait_hour: float = 60.0
    max_wait: float = 240.0          # then the truck leaves...
    wasted: float = 0.6              # ...and this share of the price is still due

    def price(self, km):
        return self.fixed + self.per_km * km


HAULIERS = (Haulier("Own truck", 110, 1.00, 6 * HOUR, 6 * HOUR, 60, 1, wasted=0.5), Haulier("Contract", 120, 1.10, 24 * HOUR, 24 * HOUR, 120, 3), Haulier("Regional", 140, 1.40, 8 * HOUR, 8 * HOUR, 90, 3),
            Haulier("Spot", 180, 1.95, 3 * HOUR, 3 * HOUR, 80, 50))


def tanks(calls, quantiles, slack=(4.0, 36.0), seed=0) -> list[dict]:
    """One to three tanks per real container call. `quantiles` is the forecast error of the ETA."""
    out = []
    for c, q in zip(calls, quantiles):
        r, (lat, lon, port) = random.Random(f"tanks-{seed}-{c['id']}"), PORTS[c["port"], c["area"]]
        for _ in range(r.randint(1, 3)):
            city = r.choice(list(CITIES))
            km = 1.3 * max(8.0, crow((lat, lon), CITIES[city]))
            drive = km / 65 * 60 + (45 if km > 290 else 0) + 45                     # a break on long trips, and unloading
            out.append(dict(id=len(out), ship=c["id"], name=c["name"], port=port, city=city, km=round(km), drive=drive, eta=c["eta"], q=np.asarray(q, float),
                            start=max(c["said"], c["eta"] - HORIZON), arrival=c["ata"], real_drive=drive * r.choice((0.92, 0.98, 1.0, 1.08, 1.2, 1.45)),
                            due=c["eta"] + HANDLING + drive + r.uniform(*slack) * HOUR))
    return out


def futures(tank, now) -> np.ndarray:
    """Equally likely arrival times, given that the ship has not come in yet."""
    if tank["arrival"] <= now:
        return np.array([tank["arrival"]])
    q = tank["q"]
    lo, hi = max(1.0, q[1] - q[0]), max(1.0, q[4] - q[3])
    v = tank["eta"] + np.array([q[0] - 1.5 * lo, *q, q[4] + 1.5 * hi, q[4] + 5 * hi])
    past = float(np.interp(now, v, GRID))
    return np.maximum(now + 15, np.interp(past + U * (1 - past), GRID, v))


def lateness(tank, pickup) -> np.ndarray:
    """Expected cost of delivering late for each pickup time."""
    x = np.asarray(pickup)[..., None] + tank["drive"] * DRIVE - tank["due"]
    return ((x > 0) * (LATE_ONCE + LATE_HOUR * x / HOUR)).mean(-1)


def on_arrival(tank, ready, hauliers) -> np.ndarray:
    """Cost, per future, of booking the best haulier once the ship is in."""
    return np.min([h.price(tank["km"]) + lateness(tank, np.maximum(ready, ready - HANDLING + h.notice)) for h in hauliers], axis=0)


def slot_costs(tank, h: Haulier, slots, ready, hauliers) -> np.ndarray:
    """Expected cost of having haulier h at the terminal at each of `slots`."""
    price, wait = h.price(tank["km"]), np.maximum(0.0, ready - slots[:, None])
    held = price + h.wait_hour * np.maximum(0.0, wait - h.free_wait) / HOUR + lateness(tank, np.maximum(ready, slots[:, None]))
    lost = h.wasted * price + on_arrival(tank, ready, hauliers)
    return np.where(wait <= h.max_wait, held, lost).mean(1)


def change_cost(booking, now) -> float:
    h, slot = booking
    return h.change if now > slot - h.window else 0.0


class Engine:
    """Every hour, weighs every haulier and pickup hour against every future of the ship, then
    shares scarce trucks between tanks with an exact assignment."""

    def __init__(self, hauliers=HAULIERS, see=futures):
        self.hauliers, self.see = hauliers, see

    def options(self, tank, now, booking) -> dict:
        """(haulier index, day) -> (expected cost, booking); key None means book nothing yet."""
        arrival = self.see(tank, now)
        ready, undo = arrival + HANDLING, change_cost(booking, now) if booking else 0.0
        first, last = math.ceil(now / HOUR), math.ceil(max(ready.max(), tank["due"]) / HOUR) + 24
        spot = [h for h in self.hauliers if h.trucks >= PLENTY]
        out = {None: (float(on_arrival(tank, ready, spot).mean()) + undo, None)}
        if tank["arrival"] <= now:
            out[None] = (1e6, None)                                   # it is here: nothing left to wait for
        for i, h in enumerate(self.hauliers):
            slots = np.arange(max(first, math.ceil((now + h.notice) / HOUR)), last + 1 + h.notice // HOUR) * HOUR
            cost = slot_costs(tank, h, slots, ready, spot) + undo
            days = slots // DAY
            for d in np.unique(days):
                j = np.flatnonzero(days == d)
                k = j[np.argmin(cost[j])]
                out[i, int(d)] = (float(cost[k]), (h, float(slots[k])))
            if tank["arrival"] > now and h.trucks < PLENTY:
                # Waiting for the ship and then calling h also takes one of h's trucks, on the day the ship is expected.
                later = np.maximum(ready, ready - HANDLING + h.notice)
                key, cost_later = (i, int(np.median(later) // DAY)), float((h.price(tank["km"]) + lateness(tank, later)).mean()) + undo
                if key not in out or cost_later < out[key][0]:
                    out[key] = (cost_later, None)
        if booking:
            keep = float(slot_costs(tank, booking[0], np.array([booking[1]]), ready, spot)[0])
            key = (self.hauliers.index(booking[0]), int(booking[1] // DAY))
            if key not in out or keep <= out[key][0] + 1e-9:
                out[key] = (keep, booking)
        return out

    def plan(self, now, open_, booked, free) -> dict:
        """`free(haulier, port, day)` is the number of trucks not tied to pickups under way."""
        opts = [self.options(t, now, booked.get(t["id"])) for t in open_]
        best = {t["id"]: min(o, key=lambda k: o[k][0]) for t, o in zip(open_, opts)}
        out = {t["id"]: o[best[t["id"]]][1] for t, o in zip(open_, opts)}
        use: dict = {}
        for t in open_:
            if best[t["id"]]:
                i, d = best[t["id"]]
                use[i, t["port"], d] = use.get((i, t["port"], d), 0) + 1
        if all(n <= free(self.hauliers[i], p, d) for (i, p, d), n in use.items()):
            return out                                                # nobody competes for a truck
        cols = sorted({(k[0], t["port"], k[1]) for t, o in zip(open_, opts) for k in o if k})
        cols = [c for c in cols for _ in range(min(len(open_), max(0, free(self.hauliers[c[0]], c[1], c[2]))))]
        cost = np.full((len(open_), len(cols) + len(open_)), 1e9)
        for r, (t, o) in enumerate(zip(open_, opts)):
            for c, (i, p, d) in enumerate(cols):
                if p == t["port"] and (i, d) in o:
                    cost[r, c] = o[i, d][0]
            cost[r, len(cols) + r] = o[None][0]
        for r, c in zip(*linear_sum_assignment(cost)):
            out[open_[r]["id"]] = opts[r][(cols[c][0], cols[c][2])][1] if c < len(cols) else None
        return out


def knows_all(tank, now) -> np.ndarray:
    return np.array([tank["arrival"]])


def trusts_eta(tank, now) -> np.ndarray:
    return np.array([tank["arrival"] if tank["arrival"] <= now else max(now + 15, tank["eta"])])


class Rule(Engine):
    """What a careful planner can do without a forecast: book the cheapest haulier who can still come
    at ETA + handling + a fixed margin. Once the ship is in, choose the best option, like the engine."""

    def __init__(self, margin: float | None, hauliers=HAULIERS):
        super().__init__(hauliers)
        self.margin = margin                                          # None: book only after arrival

    def options(self, tank, now, booking):
        if tank["arrival"] <= now:
            return super().options(tank, now, booking)
        if booking:
            return {None: (1e6, None), (self.hauliers.index(booking[0]), int(booking[1] // DAY)): (-1e6, booking)}
        out = {None: (1e5, None)}
        if self.margin is not None:
            slot = math.ceil((tank["eta"] + HANDLING + self.margin) / HOUR) * HOUR
            for i, h in enumerate(self.hauliers):
                if slot >= now + h.notice:
                    out[i, int(slot // DAY)] = (h.price(tank["km"]), (h, slot))
        return out


class Desk:
    """The bookings, trucks and costs of one planner. The backtest and the live run both use it."""

    def __init__(self, planner):
        self.planner, self.open, self.booked, self.used, self.bill = planner, [], {}, {}, {}

    def take(self, tank):
        self.open.append(tank)
        self.bill[tank["id"]] = dict(price=0.0, waiting=0.0, wasted=0.0, changes=0.0, bookings=0)

    def drop(self, id_):
        self.open = [t for t in self.open if t["id"] != id_]
        self.booked.pop(id_, None)
        self.bill.pop(id_, None)

    def settle(self, now) -> list[dict]:
        """Trucks that are, or were, at the terminal. A truck has left empty only if the ship is known to have
        come too late, or was still seen at sea (`at_sea`, live run only) when it could no longer make it."""
        left, rows = [], []
        for t in self.open:
            b = self.booked.get(t["id"])
            if b is None or b[1] > now:
                left.append(t)
                continue
            (h, slot), ready = b, t["arrival"] + HANDLING
            key = (h.name, t["port"], int(slot // DAY))
            if ready <= slot + h.max_wait and ready <= now:
                pickup = max(slot, ready)
                self.used[key], done = self.used.get(key, 0) + 1, pickup + t["real_drive"]
                x, m = max(0.0, done - t["due"]), self.bill.pop(t["id"])
                m.update(price=h.price(t["km"]), waiting=h.wait_hour * max(0.0, pickup - slot - h.free_wait) / HOUR)
                rows.append(dict(m, id=t["id"], ship=t["ship"], eta=t["eta"], haulier=h.name, pickup=pickup, late_h=x / HOUR,
                                 late=LATE_ONCE + LATE_HOUR * x / HOUR if x > 0 else 0.0))
                rows[-1]["cost"] = sum(rows[-1][k] for k in ("price", "waiting", "wasted", "changes", "late"))
                del self.booked[t["id"]]
            else:
                leaves = slot + h.max_wait
                too_late = ready > leaves if ready < math.inf else t["at_sea"] + HANDLING > leaves
                if leaves <= now and too_late:
                    self.used[key] = self.used.get(key, 0) + 1
                    self.bill[t["id"]]["wasted"] += h.wasted * h.price(t["km"])
                    del self.booked[t["id"]]
                left.append(t)
        self.open = left
        return rows

    def decide(self, now) -> list[tuple]:
        """Asks the planner about every tank whose truck is not at the terminal. Returns what changed."""
        ask, changes = [t for t in self.open if t["id"] not in self.booked or self.booked[t["id"]][1] > now], []
        if not ask:
            return changes
        used = dict(self.used)
        for t in self.open:
            if t["id"] in self.booked and self.booked[t["id"]][1] <= now:       # waiting at the gate: still occupies its truck
                h, slot = self.booked[t["id"]]
                used[h.name, t["port"], int(slot // DAY)] = used.get((h.name, t["port"], int(slot // DAY)), 0) + 1
        plan = self.planner.plan(now, ask, self.booked, lambda h, p, d: h.trucks - used.get((h.name, p, d), 0))
        for t in ask:
            new, old = plan[t["id"]], self.booked.get(t["id"])
            if new == old:
                continue
            if old:
                self.bill[t["id"]]["changes"] += change_cost(old, now)
                del self.booked[t["id"]]
            if new:
                self.booked[t["id"]] = new
                self.bill[t["id"]]["bookings"] += 1
            changes.append((now, t["id"], old and (old[0].name, old[1]), new and (new[0].name, new[1])))
        return changes


def simulate(tanks, planner, step=HOUR, trace=None) -> list[dict]:
    """Plays the calendar hour by hour. The planner learns of an arrival at the first tick after it."""
    todo, desk, rows = sorted(tanks, key=lambda t: t["start"]), Desk(planner), []
    now, i = math.floor(todo[0]["start"] / step) * step, 0
    while i < len(todo) or desk.open:
        if not desk.open:
            now = max(now, math.floor(todo[i]["start"] / step) * step)
        now += step
        while i < len(todo) and todo[i]["start"] <= now:
            desk.take(todo[i])
            i += 1
        rows += desk.settle(now)
        changes = desk.decide(now)
        if trace is not None:
            trace += changes
    return sorted(rows, key=lambda r: r["id"])


def cheaper(hauliers, **kw):
    """The same hauliers with some terms changed, for sensitivity checks."""
    return tuple(replace(h, **{k: f(getattr(h, k)) for k, f in kw.items()}) for h in hauliers)
