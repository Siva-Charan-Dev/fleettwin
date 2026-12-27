"""The live track record: books trucks for real ships before they arrive, and is graded afterwards.

    python -m fleettwin.track <folder of the ship-times branch>

Runs every hour on GitHub, after scripts/record_etas.py. It reads only what that script has saved, so
any decision can be recomputed. Two planners get the same simulated tanks: the engine, and the rule
"announced time + 6 hours". Every decision is committed in the hour it is made. Nothing is filled in
afterwards: an hour without a run is an hour without decisions, for both.

    track/tanks.csv       the simulated tanks, written when their ship comes within three days
    track/decisions.csv   every booking, change and cancellation, when it was made
    track/results.csv     what each tank cost under each planner
    track/scoreboard.json for the live page
    track/state.json      open bookings, to continue an hour later
"""
import csv
import hashlib
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from . import booking, ships
from .booking import DAY, HANDLING, HAULIERS, HORIZON, HOUR, PORTS, Desk, Engine, Rule, change_cost, tanks
from .geo import crow

ROOT = Path(__file__).parents[2]
FORECAST = ROOT / "site" / "forecast.json"
CONTAINER = "50"
MARGIN = 6 * HOUR                    # the best simple rule of the backtest, chosen on 2025
SHIFT = 3 * HOUR                     # the rule books again when the announced time moves this much
GIVE_UP = 72 * HOUR                  # no arrival this long after the announced time: the call was cancelled
BERTH_KM, SEA_KM, STILL = 3.0, 5.0, 0.5
PLANNERS = ("engine", "rule")
BY_NAME = {h.name: h for h in HAULIERS}
TANK = ["taken_at", "tank", "call", "ship", "port", "city", "km", "announced", "due"]
DECISION = ["decided_at", "planner", "tank", "ship", "announced", "arrived", "from_haulier", "from_time", "to_haulier", "to_time", "code"]
RESULT = ["finished_at", "tank", "planner", "ship", "port", "city", "first_announced", "arrival", "arrival_from", "due", "haulier", "pickup",
          "price", "waiting", "wasted", "changes", "late", "late_h", "bookings", "cost", "code"]


class LiveRule(Rule):
    """The simple rule, for announced times that move: it books again when the time has shifted by three hours."""

    def options(self, tank, now, booked):
        if not booked or tank["arrival"] <= now:
            return super().options(tank, now, booked)
        keep = super().options(tank, now, booked)
        target = math.ceil((tank["eta"] + HANDLING + self.margin) / HOUR) * HOUR
        if abs(target - booked[1]) < SHIFT:
            return keep
        fresh = {k: (c + change_cost(booked, now), b) for k, (c, b) in super().options(tank, now, None).items() if k}
        return {**{k: ((1e4, b) if k else (c, b)) for k, (c, b) in keep.items()}, **fresh} if fresh else keep


def code() -> str:
    """Names the exact decision logic. If it changes, the results say so."""
    text = "".join(Path(p).read_text(encoding="utf8") for p in (booking.__file__, __file__, FORECAST))
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def iso(m) -> str:
    return "" if m is None or math.isinf(m) else (ships.EPOCH + timedelta(minutes=round(m))).strftime("%Y-%m-%dT%H:%MZ")


def table(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def append(path: Path, cols, rows):
    new = not path.exists()
    if rows or new:
        with path.open("a", encoding="utf8", newline="") as f:
            w = csv.DictWriter(f, cols, lineterminator="\n")
            if new:
                w.writeheader()
            w.writerows(rows)


def month_files(folder: Path, now) -> list[dict]:
    """Positions of this month and the last, oldest first."""
    t = ships.EPOCH + timedelta(minutes=now)
    months = {(t - timedelta(days=d)).strftime("%Y-%m") for d in (0, 28 if t.day > 28 else t.day)}
    return [r for m in sorted(months) for r in table(folder / "positions" / f"{m}.csv")]


def errors(table_, eta, said) -> list[float]:
    return table_["errors"][sum((eta - said) / 60 >= h for h in table_["notice_hours"])]


class Track:
    def __init__(self, folder):
        self.folder, self.dir = Path(folder), Path(folder) / "track"
        self.forecast, self.code = json.loads(FORECAST.read_text(encoding="utf8")), code()
        self.desks = dict(engine=Desk(Engine()), rule=Desk(LiveRule(MARGIN)))
        self.tanks, self.seen, self.done = {}, set(), {}
        self.meta = dict(started=None, last=None, runs=0, missed_hours=0, cancelled=0, codes=[])
        if (self.dir / "state.json").exists():
            self.load(json.loads((self.dir / "state.json").read_text(encoding="utf8")))

    # state between two runs

    def load(self, s):
        self.meta, self.seen, self.done = s["meta"], set(s["seen"]), s["done"]
        self.tanks = {t["id"]: dict(t, q=np.array(t["q"]), arrival=math.inf if t["arrival"] is None else t["arrival"]) for t in s["tanks"]}
        for name, d in s["desks"].items():
            k = self.desks[name]
            k.open, k.bill = [self.tanks[i] for i in d["open"]], d["bill"]
            k.booked = {i: (BY_NAME[h], slot) for i, (h, slot) in d["booked"].items()}
            k.used = {(h, p, day): n for h, p, day, n in d["used"]}

    def dump(self) -> dict:
        today = self.meta["last"] // DAY
        return dict(meta=self.meta, seen=sorted(self.seen), done=self.done,
                    tanks=[dict(t, q=list(map(float, t["q"])), arrival=None if math.isinf(t["arrival"]) else t["arrival"]) for t in self.tanks.values()],
                    desks={n: dict(open=[t["id"] for t in d.open], bill=d.bill, booked={i: [h.name, slot] for i, (h, slot) in d.booked.items()},
                                   used=[[*k, v] for k, v in d.used.items() if k[2] >= today - 10]) for n, d in self.desks.items()})

    # one hour

    def news(self, now):
        """What is known at `now`: the latest announcement of each call, and where its ship was last seen."""
        info = {r["portCallId"]: r for r in table(self.folder / "calls.csv")}
        calls = {}
        for r in table(self.folder / "eta-revisions.csv"):
            if (r["portToVisit"], r["portAreaCode"]) in PORTS and info.get(r["portCallId"], {}).get("vesselTypeCode") == CONTAINER and r["etaTimestamp"]:
                calls[r["portCallId"]] = dict(id=r["portCallId"], name=r["vesselName"], port=r["portToVisit"], area=r["portAreaCode"], ship=info[r["portCallId"]]["imoLloyds"] or r["portCallId"],
                                              eta=ships.minutes(r["eta"]), said=ships.minutes(r["etaTimestamp"]), ata=ships.minutes(r["ata"]) if r["ata"] else math.inf)
        seen_at = {}
        for r in month_files(self.folder, now):
            t = ships.minutes(r["time"])
            if now - 5 * DAY <= t <= now:
                ship = info.get(r["portCallId"], {}).get("imoLloyds") or r["portCallId"]
                seen_at.setdefault(ship, []).append((t, float(r["lat"]), float(r["lon"]), float(r["speed_knots"])))
        return calls, seen_at

    @staticmethod
    def located(call, seen_at):
        """(first time the ship lay still at this terminal, last time it was seen away from it)."""
        berth, sea = math.inf, -math.inf
        for t, lat, lon, speed in sorted(seen_at.get(call["ship"], [])):
            far = crow((lat, lon), PORTS[call["port"], call["area"]][:2])
            if far <= BERTH_KM and speed < STILL and t >= call["eta"] - 12 * HOUR:      # earlier than that it is the previous visit
                berth = min(berth, t)
            elif far > SEA_KM and math.isinf(berth):
                sea = t
        return berth, sea

    def update(self, now):
        """Takes on the tanks of newly announced ships, and tells the desks what is new about the others."""
        calls, seen_at = self.news(now)
        fresh = []
        for c in calls.values():
            berth, sea = self.located(c, seen_at)
            if c["id"] not in self.seen and now < c["eta"] <= now + HORIZON and c["said"] <= now and c["ata"] > now and math.isinf(berth):
                self.seen.add(c["id"])
                for k, t in enumerate(tanks([dict(c, ata=math.inf)], [errors(self.forecast, c["eta"], c["said"])])):
                    t.update(id=f"{c['id']}-{k + 1}", start=now, first_eta=c["eta"], at_sea=sea, arrival_from="")
                    self.tanks[t["id"]] = t
                    fresh.append(t)
                    for d in self.desks.values():
                        d.take(t)
        for t in list(self.tanks.values()):
            c = calls.get(t["ship"])
            if c and math.isinf(t["arrival"]):                        # the first proof of arrival counts, and stays
                berth, sea = self.located(c, seen_at)
                t.update(eta=c["eta"], q=np.array(errors(self.forecast, c["eta"], c["said"]), float), at_sea=max(t["at_sea"], sea))
                if c["ata"] <= now or berth <= now:
                    t.update(arrival=c["ata"] if c["ata"] <= now else berth, arrival_from="port" if c["ata"] <= now else "position")
            if math.isinf(t["arrival"]) and now > t["eta"] + GIVE_UP:
                for d in self.desks.values():
                    d.drop(t["id"])
                del self.tanks[t["id"]]
                self.meta["cancelled"] += 1
        return fresh

    def tick(self, now):
        """One run. Returns the new rows of tanks.csv, decisions.csv and results.csv."""
        last = self.meta["last"]
        if last is not None:
            self.meta["missed_hours"] += max(0, round((now - last) / HOUR) - 1)
        self.meta.update(started=self.meta["started"] or now, last=now, runs=self.meta["runs"] + 1, codes=self.meta["codes"] + [self.code] * (self.code not in self.meta["codes"]))
        fresh, decisions, results = self.update(now), [], []
        for name, desk in self.desks.items():
            for r in desk.settle(now):
                self.done.setdefault(r["id"], {})[name] = dict(r, finished=now)
            for at, i, old, new in desk.decide(now):
                t = self.tanks[i]
                decisions.append(dict(decided_at=iso(at), planner=name, tank=i, ship=t["name"], announced=iso(t["eta"]), arrived=iso(t["arrival"]), from_haulier=old[0] if old else "",
                                      from_time=iso(old[1]) if old else "", to_haulier=new[0] if new else "", to_time=iso(new[1]) if new else "", code=self.code))
        for i in [i for i, r in self.done.items() if len(r) == len(PLANNERS)]:      # compared only once both have finished
            t = self.tanks.pop(i)
            for name, r in self.done.pop(i).items():
                money = {k: round(r[k], 2) for k in ("price", "waiting", "wasted", "changes", "late", "late_h", "cost")}
                results.append(dict(money, finished_at=iso(r["finished"]), tank=i, planner=name, ship=t["name"], port=t["port"], city=t["city"], first_announced=iso(t["first_eta"]), arrival=iso(t["arrival"]),
                                    arrival_from=t["arrival_from"], due=iso(t["due"]), haulier=r["haulier"], pickup=iso(r["pickup"]), bookings=r["bookings"], code=self.code))
        new = [dict(taken_at=iso(now), tank=t["id"], call=t["ship"], ship=t["name"], port=t["port"], city=t["city"], km=t["km"], announced=iso(t["eta"]), due=iso(t["due"])) for t in fresh]
        return new, decisions, results

    def run(self, now):
        if self.meta["last"] is not None and now <= self.meta["last"]:
            return None
        new, decisions, results = self.tick(now)
        self.dir.mkdir(parents=True, exist_ok=True)
        append(self.dir / "tanks.csv", TANK, new)
        append(self.dir / "decisions.csv", DECISION, decisions)
        append(self.dir / "results.csv", RESULT, results)
        for name, obj in (("scoreboard", self.scoreboard()), ("state", self.dump())):
            (self.dir / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf8", newline="\n")
        return len(new), len(decisions), len(results)

    def scoreboard(self) -> dict:
        rows = {p: [] for p in PLANNERS}
        for r in table(self.dir / "results.csv"):
            rows[r["planner"]].append(r)
        n, m = len(rows["engine"]), self.meta
        cost = {p: [float(r["cost"]) for r in v] for p, v in rows.items()}
        gap = [e - r for e, r in zip(*cost.values())]
        out = dict(started=iso(m["started"]), updated=iso(m["last"]), runs=m["runs"], missed_hours=m["missed_hours"], cancelled=m["cancelled"], versions=len(m["codes"]), tanks=n,
                   ships=len({r["tank"].split("-")[0] for r in rows["engine"]}), by_position=sum(r["arrival_from"] == "position" for r in rows["engine"]),
                   engine_cheaper=sum(g < -0.5 for g in gap), same=sum(abs(g) <= 0.5 for g in gap), rule_cheaper=sum(g > 0.5 for g in gap), change=None,
                   planners={p: dict(cost=round(sum(cost[p]) / n, 1), late=round(sum(float(r["late"]) > 0 for r in v) / n, 4), bookings=round(sum(int(r["bookings"]) for r in v) / n, 2)) if n else None
                             for p, v in rows.items()})
        weeks = {int(ships.minutes(r["first_announced"]) // (7 * DAY)) for r in rows["engine"]}
        if n >= 100 and len(weeks) >= 4:                              # before that, luck decides
            from .shipbench import compare
            a, b = ([dict(eta=ships.minutes(r["first_announced"]), cost=float(r["cost"])) for r in rows[p]] for p in PLANNERS)
            out["change"] = {k: round(v, 4) for k, v in compare(a, b).items()}

        def booked(p, t):
            if t["id"] in self.done and p in self.done[t["id"]]:
                return dict(haulier=self.done[t["id"]][p]["haulier"], time=iso(self.done[t["id"]][p]["pickup"]), collected=True)
            b = self.desks[p].booked.get(t["id"])
            return b and dict(haulier=b[0].name, time=iso(b[1]))
        out["open"] = [dict(tank=t["id"], ship=t["name"], port=t["port"], city=t["city"], announced=iso(t["eta"]), arrived=iso(t["arrival"]), due=iso(t["due"]), **{p: booked(p, t) for p in PLANNERS})
                       for t in sorted(self.tanks.values(), key=lambda t: (t["eta"], t["id"]))]
        out["latest"] = [dict(tank=e["tank"], ship=e["ship"], city=e["city"], arrival=e["arrival"], engine=dict(haulier=e["haulier"], cost=float(e["cost"])), rule=dict(haulier=r["haulier"], cost=float(r["cost"])))
                         for e, r in list(zip(rows["engine"], rows["rule"]))[:-31:-1]]
        return out


def main(folder):
    now = (datetime.now(timezone.utc) - ships.EPOCH).total_seconds() // 60
    done = Track(folder).run(float(now))
    print("already ran this minute" if done is None else "{} new tanks, {} decisions, {} results".format(*done))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "results/ship-times")
