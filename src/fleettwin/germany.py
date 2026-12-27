"""Germany: loads the DT-DISPO export of a freight forwarder's TMS (see README).

Real: pickup and delivery points (shifted a few km for privacy), earliest pickup and
latest delivery, routed truck distance and time, and which truck the dispatchers chose.
Not in the export: booking times, actual arrivals, cargo, truck type.

Only forwarder 1 is used. Forwarder 2 runs every trip out of a single depot, so its
empty kilometres are nearly fixed whatever the plan.
"""
import csv
from pathlib import Path

PATH = Path("data/raw/dt_dispo/dataset_hdv_order_data.csv")
TRAIN_DAYS, TEST_DAYS = range(2, 89), range(89, 129)
MIN_TRIPS = 30                    # days with fewer trips are holidays or partial exports


def _hhmm(s: str) -> int:
    h, m = s.split(":")[:2]              # a few very long trips are written HH:MM:SS
    return int(h) * 60 + int(m)


def read_trips(path=PATH) -> list[dict]:
    if not Path(path).exists():
        raise SystemExit("Real data is missing. See 'Get the data' in README.md.")
    out = []
    with open(path, encoding="utf8") as f:
        for r in csv.DictReader(f):
            if r["forwarder_id"] != "1":
                continue
            a, b = ((float(r[f"trip_{e}_coords_lat"]), float(r[f"trip_{e}_coords_lon"])) for e in ("start", "end"))
            ws, we = _hhmm(r["trip_window_start_time_hhmm"]), _hhmm(r["trip_window_end_time_hhmm"])
            we += 1440 * (int(r["duration_day_count_d"]) - 1)
            if we <= ws:                      # 00:00 to 00:00 means no window was entered
                ws, we = 0, 1440
            out.append(dict(day=int(r["day_id"]), trip=int(r["trip_id"]), truck=int(float(r["truck_id"])) if r["truck_id"] else None,
                            a="%.5f,%.5f" % a, b="%.5f,%.5f" % b, pa=a, pb=b, ready=float(ws), due=float(we),
                            km=float(r["trip_distance_km"]), mins=float(_hhmm(r["trip_duration_hhmm"]))))
    return out


def positions(trips) -> dict[str, tuple]:
    return {g[k]: g["p" + k] for g in trips for k in "ab"}


def day_trips(trips, day) -> list[dict]:
    """Trips the forwarder's own trucks carried. Rows without a truck (7.6%) are left out."""
    return [g for g in trips if g["day"] == day and g["truck"] is not None]


def last_drops(trips, day) -> dict[int, str]:
    """Where each truck ended its most recent earlier day: the real starting position."""
    out = {}
    for g in trips:                           # file is in day, trip order
        if g["day"] < day and g["truck"] is not None:
            out[g["truck"]] = g["b"]
    return out
