"""Saves every announced arrival time of freight ships, and where the ships still on their way are.

    python scripts/record_etas.py [folder]

The public archive overwrites a ship's ETA when it changes and keeps no old positions, so nobody can
look up later what was known at the time. Run every hour, this builds that missing history:
calls.csv, eta-revisions.csv and positions/<year-month>.csv. Rows are only added.
Source: Fintraffic / digitraffic.fi, licence CC BY 4.0.
"""
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fetch_ships import AIS, API, get  # noqa: E402

FREIGHT = {40, 44, 50, 60, 70, 80, 81, 82, 83}       # the ship types the forecast learns from (fleettwin.ships.KINDS)
DAYS = (-3, 0, 2, 5, 10)                             # ETAs from three days ago to ten days ahead, in parts
COLS = ["portCallId", "vesselName", "imoLloyds", "portToVisit", "portAreaCode", "eta", "etaTimestamp", "ata"]
CALL = ["portCallId", "vesselTypeCode", "vesselName", "imoLloyds", "prevPort"]
POS = ["time", "mmsi", "portCallId", "lat", "lon", "speed_knots", "course", "nav_status"]


def add(path: Path, cols, rows, key=None) -> int:
    """Appends the rows that are not in the file yet, compared on their first `key` columns."""
    seen = set()
    if path.exists():
        with path.open(encoding="utf8", newline="") as f:
            seen = {tuple(r[:key]) for r in csv.reader(f)}
    fresh = [r for r in rows if tuple(r[:key]) not in seen]
    if fresh:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            if not seen:
                w.writerow(cols)
            w.writerows(fresh)
    return len(fresh)


def freight_calls(now, fetch=get) -> list[dict]:
    """Every freight call with an ETA in the period. In parts, because one answer holds at most 1,000 calls."""
    day, found = (lambda d: (now + timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")), {}
    for a, b in zip(DAYS, DAYS[1:]):
        calls = fetch(f"{API}/v1/port-calls?etaFrom={day(a)}&etaTo={day(b)}&from={day(-120)}")["portCalls"]
        if len(calls) >= 1000:
            raise RuntimeError(f"days {a} to {b}: too many calls for one request, use shorter parts")
        found |= {p["portCallId"]: p for p in calls if p["vesselTypeCode"] in FREIGHT}
    return list(found.values())


def eta_rows(calls) -> list[list[str]]:
    return [[str(p.get(k) or "") for k in COLS[:4]] + [str(a.get(k) or "") for k in COLS[4:]] for p in calls for a in p["portAreaDetails"] if a.get("eta")]


def position_rows(calls, features, vessels=()) -> list[list[str]]:
    """Latest position of each ship that has not arrived yet, with the call it is heading for next.
    Many calls lack the radio identity (MMSI); those ships are found by their IMO number."""
    heading, by_imo = {}, {v["imo"]: v["mmsi"] for v in vessels if v.get("imo")}
    for p in calls:
        due = [a["eta"] for a in p["portAreaDetails"] if a.get("eta")]
        mmsi = p.get("mmsi") or by_imo.get(p.get("imoLloyds"))
        if mmsi and due and not any(a.get("ata") for a in p["portAreaDetails"]):
            heading[mmsi] = min(heading.get(mmsi, ("~",)), (min(due), p["portCallId"]))
    out = []
    for x in features:
        v = x["properties"]
        if x["mmsi"] in heading:
            at = datetime.fromtimestamp(v["timestampExternal"] / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            lon, lat = x["geometry"]["coordinates"][:2]
            out.append([str(c) for c in (at, x["mmsi"], heading[x["mmsi"]][1], round(lat, 4), round(lon, 4), v["sog"], v["cog"], v["navStat"])])
    return sorted(out)


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "results/ship-times")
    now = datetime.now(timezone.utc)
    calls = freight_calls(now)
    print(add(out / "eta-revisions.csv", COLS, eta_rows(calls)), "new announcements or arrivals")
    add(out / "calls.csv", CALL, [[str(p.get(k) or "") for k in CALL] for p in calls], key=1)
    rows = position_rows(calls, get(f"{AIS}/v1/locations")["features"], get(f"{AIS}/v1/vessels"))
    print(add(out / "positions" / f"{now:%Y-%m}.csv", POS, rows, key=2), "new positions of", len(rows), "ships on their way")


if __name__ == "__main__":
    main()
