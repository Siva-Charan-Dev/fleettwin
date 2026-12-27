"""Live fleet state, rebuilt from an unreliable stream.

Every field is a last-write-wins register versioned by (event_time, seq). Merging
registers is commutative, associative and idempotent, so any arrival order and any
number of duplicates converge to the same state (tests/test_state.py checks this
with property-based shuffles). No buffering is needed and no latency is added.
"""
import hashlib
import json

from .events import Event
from .geo import EMPTY, crow

ACTIVITY = {"truck_available", "inspection_failed", "truck_repaired", "leg_started", "leg_completed", "order_delivered"}
MATERIAL = {"order_created", "inspection_failed", "truck_repaired", "delay_reported", "truck_available"}
ALLOWED_LATENESS = 360.0


class FleetState:
    def __init__(self, typical=(1.0, 1.0, 1.0)):
        self.seen: dict[str, float] = {}
        self.watermark = 0.0
        self.stats = dict(accepted=0, duplicate=0, out_of_order=0, too_late=0)
        self.activity: dict[int, Event] = {}
        self.pos: dict[int, Event] = {}
        self.delays: dict[int, dict[str, Event]] = {}
        self.orders: dict[int, dict] = {}
        self.progress: dict[int, tuple] = {}    # order -> (version, "active" | "done", truck)
        self.legs: dict[str, dict] = {}         # finished legs: ETA training samples
        self.inspections: dict[str, tuple] = {}
        self.ages: dict[int, int] = {}
        self.home: dict[int, Event] = {}        # last report made while standing still: tank and approvals
        self.typical = typical                  # usual actual / planned ratio per leg kind

    # -- ingest -----------------------------------------------------------
    def apply(self, ev: Event) -> bool:
        """Returns True if the event was new."""
        if ev.id in self.seen:
            self.stats["duplicate"] += 1
            return False
        if ev.time < self.watermark - ALLOWED_LATENESS:
            self.stats["too_late"] += 1
            return False
        if ev.time < self.watermark:
            self.stats["out_of_order"] += 1
        self.watermark = max(self.watermark, ev.time)
        self.seen[ev.id] = ev.time
        self.stats["accepted"] += 1
        if len(self.seen) % 5000 == 0:       # bounded dedupe memory
            cut = self.watermark - ALLOWED_LATENESS
            self.seen = {i: t for i, t in self.seen.items() if t >= cut}

        t = ev.type
        if t == "order_created":
            self.orders[ev.order] = dict(id=ev.order, created=ev.time, **ev.data)
        if t in ACTIVITY and self._newer(ev, self.activity.get(ev.truck)):
            self.activity[ev.truck] = ev
        if t == "gps_ping" and self._newer(ev, self.pos.get(ev.truck)):
            self.pos[ev.truck] = ev
        if t == "delay_reported":
            self.delays.setdefault(ev.truck, {})[ev.id] = ev
        if t in ("leg_started", "order_delivered"):
            old = self.progress.get(ev.order)
            if old is None or ev.version > old[0]:
                self.progress[ev.order] = (ev.version, "done" if t == "order_delivered" else "active", ev.truck)
        if t == "leg_completed":
            self.legs[ev.id] = ev.data
        if t in ("inspection_failed", "inspection_passed"):
            self.inspections[ev.id] = (ev.data["age"], t == "inspection_failed", ev.data.get("est"))
        if "tank" in ev.data and self._newer(ev, self.home.get(ev.truck)):
            self.home[ev.truck] = ev
        if "age" in ev.data:
            self.ages[ev.truck] = ev.data["age"]
        return True

    @staticmethod
    def _newer(ev, old):
        return old is None or ev.version > old.version

    # -- views ------------------------------------------------------------
    def open_orders(self) -> list[dict]:
        return [self.orders[i] for i in sorted(self.orders) if i not in self.progress]

    def digest(self) -> str:
        """Order-independent fingerprint of the logical state."""
        d = dict(act={k: e.id for k, e in self.activity.items()}, pos={k: e.id for k, e in self.pos.items()},
                 delays={k: sorted(v) for k, v in self.delays.items()}, orders=self.orders, home={k: e.id for k, e in self.home.items()},
                 progress={k: list(v) for k, v in self.progress.items()}, legs=sorted(self.legs),
                 insp=sorted(self.inspections))
        return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()

    def truck_views(self, now: float) -> list[dict]:
        """What each truck is doing and how much of it is left, for the twin and solver."""
        out = []
        for k in sorted(self.activity):
            e = self.activity[k]
            d, h = e.data, self.home.get(k)
            h = h.data if h else {}
            v = dict(id=k, age=self.ages.get(k, 5), order=e.order, until=now, frac=0.0, delay=0.0, a=None, b=None, extra=0.0,
                     duty=d.get("duty", 0.0), tank=h.get("tank"), since=d.get("since", e.time))
            if "adr" in h:
                v["adr"] = h["adr"]
            if e.type in ("truck_available", "truck_repaired", "order_delivered"):
                v.update(stage="idle", loc=d["loc"], order=None)
            elif e.type == "inspection_failed":
                v.update(stage="repair", loc=d["loc"], until=max(e.time + d["est"], now + 15), order=None)
            elif e.type == "leg_started":
                v.update(stage="empty" if d["kind"] == EMPTY else "loaded", loc=d["b"], a=d["a"], b=d["b"], extra=d["extra"], **self._leg_left(k, e, now))
            elif d["kind"] == EMPTY:      # at the pickup, waiting for the load
                ready = self.orders.get(e.order, {}).get("ready", e.time)
                v.update(stage="waiting", loc=d["b"], until=max(now, e.time, ready))
            else:                         # delivered; the order_delivered event is still in flight
                v.update(stage="idle", loc=d["b"], order=None)
            out.append(v)
        return out

    def _leg_left(self, k, start: Event, now):
        d = start.data
        total, guess = crow(d["a"], d["b"]), max(5.0, d["mins"] * self.typical[d["kind"]] + d["extra"])
        done, since = 0.0, start.time
        p = self.pos.get(k)
        if p is not None and p.version > start.version and total > 0:
            done, since = min(1.0, crow(d["a"], p.data["pos"]) / total), p.time
        delay = 0.0
        for e in self.delays.get(k, {}).values():
            if e.version > start.version:
                delay += max(0.0, e.data["est"] - (now - e.time))
        if delay == 0.0:
            done += (now - since) / guess
        return dict(frac=max(0.03, 1.0 - done), delay=delay)
