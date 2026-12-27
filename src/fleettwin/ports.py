"""Live forecast test in ports the model has never seen: Rotterdam and Singapore.

    python -m fleettwin.ports <folder>        # one run: new announcements, forecasts, arrivals, score
    python -m fleettwin.ports table           # rebuild site/freight.json from the Finnish archive

Each run looks at the cargo ships and tankers around both ports. When a ship heading there announces a new
arrival time (ETA), a forecast is written down before the ship is in. The forecast is the plain Finnish table
by notice: how far off were ETAs in Finland that were announced this long ahead? Ro-ro ships are left out,
as ferries on fixed schedules would make far-ahead ETAs look too good.
Once the ship lies at a quay, the forecast and the bare announcement are compared.

Crews seem to type the time they meet the pilot, an hour or more before the quay. So from the 30th arrival in a port on, a
second forecast is written beside the first: the same table, shifted to fit the arrivals seen there until then.

Only our own results are stored: forecasts, arrival times and scores. Positions stay out, because AISHub, one
of the sources, does not allow passing them on. Times are minutes since 2024-01-01 UTC.
"""
import csv
import hashlib
import json
import math
import random
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from .ships import EPOCH, LEADS, QS, lead_bucket

API = "https://ais.openwaters.io/v1/vessels"
AGENT = "fleettwin/1.0 (https://github.com/Siva-Charan-Dev/fleettwin)"
CREDIT = "Open Waters AIS (https://openwaters.io/ais/). Data: AISHub contributors (https://www.aishub.net)."
TABLE = Path(__file__).parents[2] / "site" / "freight.json"
# look: where ships are picked up. port: harbours without the anchorages at sea. Both south, west, north, east.
PORTS = {"Rotterdam": dict(look=(47.1, -0.8, 56.8, 8.9), port=(51.84, 3.96, 52.01, 4.55), code=r"RTM|ROTT|MAASV|EUROPO"),
         "Singapore": dict(look=(-3.6, 98.9, 6.1, 108.7), port=(1.17, 103.58, 1.34, 104.05), code=r"SGSIN|SINGAP|^SIN(?!E)|SGPEB|SGJUR|^SG")}
HOUR, DAY = 60.0, 1440.0
CLIP = 48 * HOUR                     # as in the benchmark: further off is not a forecast error but a wrong entry
STILL, STAY = 0.5, 60.0              # arrived: slower than this for an hour in the port, not at anchor; the first still minute counts
LOOKUPS = 40                         # track requests per run; the free limit is 12 a minute
LEARN, RECENT = 30, 500               # the local forecast starts after this many arrivals and uses at most the newest 500
ENOUGH, WEEKS = 200, 4               # no verdict before this many arrivals and weeks
FORECASTS = ["made", "call", "port", "ship", "imo", "announced", "p10", "p25", "p50", "p75", "p90", "local_p10", "local_p25", "local_p50", "local_p75", "local_p90", "version"]
ARRIVALS = ["call", "port", "ship", "arrived", "forecast_made", "announced", "p10", "p90", "loss_announced", "loss_forecast", "in_range", "loss_local", "in_local_range"]


def iso(m: float) -> str:
    return (EPOCH + timedelta(minutes=round(m))).strftime("%Y-%m-%dT%H:%MZ")


def mins(s: str) -> float:
    return (datetime.fromisoformat(s.replace("Z", "+00:00")) - EPOCH).total_seconds() / 60


def get(url: str, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=60) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            code = getattr(e, "code", 0)
            if i == tries - 1 or 400 <= code < 500 and code != 429:
                raise
            time.sleep(min(90, int(e.headers.get("Retry-After") or 20) if code == 429 else 10))


def eta_minutes(text, now: float):
    """Ships send month, day and time without a year: take the year that is closest to now."""
    m = re.fullmatch(r"(\d\d)-(\d\d) (\d\d):(\d\d)", text or "")
    if not m:
        return None
    year, out = (EPOCH + timedelta(minutes=now)).year, []
    for y in (year - 1, year, year + 1):
        try:
            out.append((datetime(y, *map(int, m.groups()), tzinfo=timezone.utc) - EPOCH).total_seconds() / 60)
        except ValueError:                                                         # 00-00 24:60 means "not set"
            pass
    return min(out, key=lambda t: abs(t - now)) if out else None


def heading_for(port: str, destination) -> bool:
    last = re.sub(r"[^A-Z>]", "", (destination or "").upper()).split(">")[-1]       # "DE HAM > NL RTM" is heading for the last one
    return bool(re.search(PORTS[port]["code"], last))


def inside(box, lat, lon) -> bool:
    return box[0] <= lat <= box[2] and box[1] <= lon <= box[3]


def arrival(track: dict, box) -> float | None:
    """The first still minute of a stay of an hour or more in the port."""
    p, line = track["properties"], (track.get("geometry") or {}).get("coordinates") or []
    if track.get("geometry") and track["geometry"]["type"] == "Point":
        line = [line]
    start = None
    for (lon, lat, *_), t, v, status in zip(line, p.get("times") or [], p.get("sog") or [], p.get("nav_status") or []):
        if v is None:
            continue
        t = mins(t)
        if v < STILL and status != 1 and inside(box, lat, lon):
            start = t if start is None else start
            if t - start >= STAY:
                return start
        else:
            start = None
    return None


def pinball(error: float, q) -> float:
    return float(np.mean([max(p * (error - x), (p - 1) * (error - x)) for p, x in zip(QS, q)]))


def compare(rows, new="loss_forecast", old="loss_announced", boots=2000) -> dict | None:
    """Loss of one forecast against another; whole days are resampled, as ships in one storm are late together."""
    if len(rows) < ENOUGH or max(r["arrived"] for r in rows) - min(r["arrived"] for r in rows) < WEEKS * 7 * DAY:
        return None
    days = {}
    for r in rows:
        d = days.setdefault(int(r["arrived"] // DAY), [0.0, 0.0])
        d[0], d[1] = d[0] + r[new], d[1] + r[old]
    v, rng = list(days.values()), random.Random(0)
    f = lambda s: sum(x[0] for x in s) / sum(x[1] for x in s) - 1
    b = sorted(f(rng.choices(v, k=len(v))) for _ in range(boots))
    return dict(value=f(v), low=b[int(0.025 * boots)], high=b[int(0.975 * boots)])


class Test:
    def __init__(self, folder: Path, table=TABLE):
        self.folder, self.table = folder, json.loads(Path(table).read_text(encoding="utf8"))
        self.version = hashlib.sha256((json.dumps(self.table, sort_keys=True) + Path(__file__).read_text(encoding="utf8")).encode()).hexdigest()[:8]
        p = folder / "state.json"
        self.state = json.loads(p.read_text(encoding="utf8")) if p.exists() else dict(started=None, last=None, runs=0, missed_hours=0, ports={})
        for port in PORTS:
            self.state["ports"].setdefault(port, dict(open={}, dropped=dict.fromkeys(("changed destination", "not seen at a quay", "more than 48 h off"), 0), last=None, seen=[]))
        self.new, self.trouble = dict(forecasts=[], arrivals=[]), []

    def local(self, port, q):
        """The table's forecast, shifted by how the arrivals known so far differed from it. None while there are too few."""
        seen = self.state["ports"][port]["seen"]
        if len(seen) < LEARN:
            return None
        gap = np.array([[e - x for x in self.table["errors"][b]] for b, e in seen])
        return [round(float(x), 1) for x in np.maximum.accumulate([x + np.quantile(gap[:, i], p) for i, (x, p) in enumerate(zip(q, QS))])]

    def announce(self, port, ships, now):
        """Opens a call for each ship that is on its way here with a future ETA, and forecasts every new ETA."""
        s, box = self.state["ports"][port], PORTS[port]["port"]
        for x in ships:
            v, (lon, lat) = x["properties"], x["geometry"]["coordinates"][:2]
            if not (70 <= v.get("type", 0) <= 89 and v.get("imo") and v.get("mmsi")):       # inland barges have no IMO number
                continue
            key, here, bound = str(v["mmsi"]), inside(box, lat, lon), heading_for(port, v.get("destination"))
            call = s["open"].get(key)
            if call:
                call["here"] = here and v.get("sog", 9) < STILL
            if here:
                continue                                                  # in the port already: no new call, and no new ETA for an old one
            if not bound:
                if call:
                    del s["open"][key]
                    s["dropped"]["changed destination"] += 1
                continue
            eta = eta_minutes(v.get("eta"), now)
            if eta is None or not now < eta < now + 30 * DAY or call and call["eta"] == eta:
                continue
            q = self.table["errors"][lead_bucket(eta - now)]
            own = self.local(port, q)
            call = s["open"].setdefault(key, dict(id=f"{port[:3].upper()}-{v['imo']}-{iso(now)[:10]}", ship=v.get("name") or key, imo=v["imo"], since=now, forecasts=[]))
            call.update(eta=eta, here=False)
            call["forecasts"].append([now, eta, q, own])
            self.new["forecasts"].append([iso(now), call["id"], port, call["ship"], call["imo"], iso(eta), *(iso(eta + e) for e in q), *([iso(eta + e) for e in own] if own else [""] * 5), self.version])

    def arrive(self, port, now, fetch, budget, pause):
        """Looks up the track of ships that lie in the port, and of those overdue or out of sight."""
        s, box = self.state["ports"][port], PORTS[port]["port"]
        due = [k for k, c in s["open"].items() if c["here"] or now > c["eta"] and now - c.get("looked", -1e9) >= 6 * HOUR or now > c["eta"] + CLIP]
        due.sort(key=lambda k: (not s["open"][k]["here"], s["open"][k].get("looked", -1e9)))
        for key in due[:budget]:
            c = s["open"][key]
            start = max(c["since"], now - 80 * HOUR)
            try:
                t = arrival(fetch(f"{API}/{key}/track?from={iso(start)[:-1]}:00Z&interval=5m"), box)
            except urllib.error.HTTPError as e:
                if e.code != 404:                                         # refused or too busy: the rest waits for the next run
                    self.trouble.append(f"{port} tracks: {e!r}")
                    break
                t = None                                                  # this ship was never heard
            except OSError as e:
                self.trouble.append(f"{port} tracks: {e!r}")
                break
            pause()
            c["looked"] = now
            if t is not None:
                del s["open"][key]
                self.close(port, c, t)
            elif now > c["eta"] + CLIP:
                del s["open"][key]
                s["dropped"]["not seen at a quay"] += 1
        return len(due[:budget])

    def close(self, port, c, t):
        """Scores the last forecast that was made before the ship was in."""
        before = [f for f in c["forecasts"] if f[0] < t]
        if not before:
            return                                                       # was in before the first forecast was written
        made, eta, q, own = before[-1]
        if abs(t - eta) > CLIP:
            self.state["ports"][port]["dropped"]["more than 48 h off"] += 1
            return
        e, seen = t - eta, self.state["ports"][port]["seen"]
        seen.append([lead_bucket(eta - made), e])
        del seen[:-RECENT]
        self.new["arrivals"].append([c["id"], port, c["ship"], iso(t), iso(made), iso(eta), iso(eta + q[0]), iso(eta + q[4]), round(pinball(e, [0] * 5), 2), round(pinball(e, q), 2), int(q[0] <= e <= q[4]),
                                     *([round(pinball(e, own), 2), int(own[0] <= e <= own[4])] if own else ["", ""])])

    def run(self, now, fetch=get, pause=lambda: time.sleep(5.5)) -> list[str]:
        st, failed, left = self.state, [], LOOKUPS
        for port, p in PORTS.items():
            s = st["ports"][port]
            backup = json.dumps(s), len(self.new["forecasts"]), len(self.new["arrivals"])
            try:
                ships = fetch(f"{API}?bbox={','.join(map(str, p['look']))}&type=70-89")["features"]
                if not ships:
                    raise ValueError("no ships at all")
                self.announce(port, ships, now)
                left -= self.arrive(port, now, fetch, min(left, LOOKUPS // 2), pause)
                s["last"] = iso(now)
            except (OSError, ValueError, KeyError, TypeError) as e:      # the other port still counts
                st["ports"][port] = json.loads(backup[0])
                del self.new["forecasts"][backup[1]:], self.new["arrivals"][backup[2]:]
                failed.append(f"{port}: {e!r}"[:200])
        if len(failed) == len(PORTS):
            return failed
        if st["last"] is not None:
            st["missed_hours"] += max(0, round((now - st["last"]) / HOUR) - 1)
        st.update(started=st["started"] or iso(now), last=now, runs=st["runs"] + 1)
        self.save(now)
        return failed + self.trouble

    def save(self, now):
        self.folder.mkdir(parents=True, exist_ok=True)
        for name, cols in (("forecasts", FORECASTS), ("arrivals", ARRIVALS)):
            p = self.folder / f"{name}.csv"
            fresh = not p.exists()
            with p.open("a", encoding="utf8", newline="") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerows(([cols] if fresh else []) + self.new[name])
        self.new = dict(forecasts=[], arrivals=[])
        (self.folder / "scoreboard.json").write_text(json.dumps(self.scoreboard(now), indent=1, ensure_ascii=False) + "\n", encoding="utf8")
        (self.folder / "state.json").write_text(json.dumps(self.state, indent=1, ensure_ascii=False) + "\n", encoding="utf8")

    def scoreboard(self, now) -> dict:
        with (self.folder / "arrivals.csv").open(encoding="utf8", newline="") as f:
            done = list(csv.DictReader(f))
        out = dict(started=self.state["started"], updated=iso(now), runs=self.state["runs"], missed_hours=self.state["missed_hours"], credit=CREDIT, ports={})
        for port in PORTS:
            s, rows = self.state["ports"][port], [r for r in done if r["port"] == port]
            n, num = len(rows), [dict(arrived=mins(r["arrived"]), loss_announced=float(r["loss_announced"]), loss_forecast=float(r["loss_forecast"])) for r in rows]
            own = [dict(x, loss_local=float(r["loss_local"])) for x, r in zip(num, rows) if r["loss_local"]]
            both, k = [r for r in rows if r["loss_local"]], len(own)
            miss = sorted(abs(mins(r["arrived"]) - mins(r["announced"])) for r in rows)
            out["ports"][port] = dict(
                last=s["last"], arrivals=n, in_range=round(sum(r["in_range"] == "1" for r in rows) / n, 3) if n else None,
                loss_announced=round(sum(r["loss_announced"] for r in num) / n, 1) if n else None, loss_forecast=round(sum(r["loss_forecast"] for r in num) / n, 1) if n else None,
                median_miss=round(miss[n // 2]) if n else None, change=compare(num),
                local=dict(arrivals=k, starts_after=LEARN, in_range=round(sum(r["in_local_range"] == "1" for r in both) / k, 3) if k else None, loss=round(sum(r["loss_local"] for r in own) / k, 1) if k else None,
                           loss_forecast=round(sum(r["loss_forecast"] for r in own) / k, 1) if k else None, change=compare(own, "loss_local", "loss_forecast")),
                dropped=s["dropped"], on_the_way=len(s["open"]),
                next=[dict(ship=c["ship"], announced=iso(c["eta"]), low=iso(c["eta"] + c["forecasts"][-1][2][0]), high=iso(c["eta"] + c["forecasts"][-1][2][4])) for c in sorted(s["open"].values(), key=lambda c: c["eta"]) if c["eta"] > now][:8],
                latest=[{k: r[k] for k in ("ship", "arrived", "announced", "p10", "p90", "in_range")} for r in rows[-8:][::-1]])
        return out


def build_table(until="2026-12-01"):
    from . import ships
    cut = ships.minutes(until + "T00:00:00Z")
    calls = [c for c in ships.load()[0] if c["known"] < cut and c["kind"] != "ro-ro"]
    t = ships.LeadTable().fit(None, np.array([c["error"] for c in calls]), calls).table
    TABLE.write_text(json.dumps(dict(trained_until=until, calls=len(calls), quantiles=QS, notice_hours=LEADS, errors=[[round(float(x), 1) for x in t[k]] for k in sorted(t)]), indent=1) + "\n", encoding="utf8")
    print("wrote", TABLE, len(calls), "arrivals")


def main():
    if sys.argv[1:] == ["table"]:
        return build_table()
    now = math.floor((datetime.now(timezone.utc) - EPOCH).total_seconds() / 60)
    test = Test(Path(sys.argv[1]))
    failed = test.run(now)
    for port, s in test.state["ports"].items():
        print(port, len(s["open"]), "on the way,", s["dropped"])
    if failed:
        print("; ".join(failed), file=sys.stderr)
        sys.exit(2)                                                      # what worked is saved; any other exit code is a crash


if __name__ == "__main__":
    main()
