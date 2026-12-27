"""India: loads real Delhivery trip records (see README for the source) into plain legs.

Real: origin, destination, route type, creation / departure / arrival times, driving
time, and the routing engine's distance and time. Coordinates start from postcode
centroids and are then corrected with the straight-line distances in the records.
"""
import csv
import io
import math
import pickle
import re
import statistics
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np

RAW = Path("data/raw")
EPOCH = datetime(2018, 9, 12)
TEST_DAY = 15                     # 27 Sep 2018: where the publisher's own test split starts
TRAIN_DAYS = range(1, TEST_DAY)
TEST_DAYS = range(TEST_DAY, 22)   # 27 Sep to 3 Oct


def _minutes(s: str) -> float:
    return (datetime.fromisoformat(s) - EPOCH).total_seconds() / 60


def read_legs(path=RAW / "delhivery/delhivery_data.csv.zip") -> list[dict]:
    """One dict per trip leg. The file has several cumulative checkpoint rows per leg."""
    legs: dict = {}
    with zipfile.ZipFile(path) as z, z.open("delhivery_data.csv") as f:
        for r in csv.DictReader(io.TextIOWrapper(f, "utf8")):
            key = (r["trip_uuid"], r["source_center"], r["destination_center"], r["od_start_time"])
            g = legs.get(key)
            if g is None:
                st = [re.search(r"\(([^)]*)\)$", r[c]) for c in ("source_name", "destination_name")]
                g = legs[key] = dict(a=r["source_center"], b=r["destination_center"], ftl=r["route_type"] == "FTL",
                                     created=_minutes(r["trip_creation_time"]), start=_minutes(r["od_start_time"]),
                                     total=float(r["start_scan_to_end_scan"]), drive=0.0, mins=0.0, km=0.0, crow=0.0,
                                     sa=st[0] and st[0][1], sb=st[1] and st[1][1])
            for k, c in (("drive", "actual_time"), ("mins", "osrm_time"), ("km", "osrm_distance"),
                         ("crow", "actual_distance_to_destination")):
                g[k] = max(g[k], float(r[c]))
    return sorted(legs.values(), key=lambda g: (g["start"], g["a"], g["b"]))


def pincodes(path=RAW / "geonames/IN.zip") -> dict[str, tuple]:
    pts: dict = {}
    with zipfile.ZipFile(path) as z, z.open("IN.txt") as f:
        for line in io.TextIOWrapper(f, "utf8"):
            c = line.split("\t")
            pts.setdefault(c[1], []).append((float(c[9]), float(c[10])))
    return {p: (statistics.median(a for a, _ in v), statistics.median(b for _, b in v)) for p, v in pts.items()}


def to_xy(lat, lon):
    return (lon * 111.32 * math.cos(math.radians(20)), lat * 110.57)


def _crow(p, q):
    """Kilometres between projected points, undoing the projection's east-west stretch."""
    f = math.cos(math.radians((p[1] + q[1]) / 221.14)) / math.cos(math.radians(20))
    return math.hypot((p[0] - q[0]) * f, p[1] - q[1])


def locate(legs, pins, steps=300) -> dict[str, tuple]:
    """Least-squares positions: match recorded straight-line distances, with a weak pull
    towards the postcode centroid. Unknown postcodes start at a neighbour."""
    pairs: dict = {}
    for g in legs:
        pairs.setdefault((g["a"], g["b"]), []).append(g["crow"])
    names = sorted({c for p in pairs for c in p})
    pos = {c: to_xy(*pins[c[3:9]]) for c in names if c[3:9] in pins}
    known = set(pos)
    for _ in range(6):
        for a, b in sorted(pairs):
            for u, v in ((a, b), (b, a)):
                if u not in pos and v in pos:
                    pos[u] = (pos[v][0] + 5.0, pos[v][1] + 5.0)
    names = [c for c in names if c in pos]
    ix = {c: i for i, c in enumerate(names)}
    x0 = np.array([pos[c] for c in names])
    x, w0 = x0.copy(), np.array([0.05 if c in known else 0.0 for c in names])[:, None]
    e = [(ix[a], ix[b], statistics.median(d)) for (a, b), d in sorted(pairs.items()) if a in ix and b in ix]
    i, j, d = (np.array(v) for v in zip(*e))
    f = np.cos(np.radians((x0[i, 1] + x0[j, 1]) / 221.14)) / math.cos(math.radians(20))
    deg = np.bincount(np.r_[i, j], minlength=len(x))[:, None]
    for _ in range(steps):                # damped Jacobi iterations on the stress function
        v = x[i] - x[j]
        s = np.stack([v[:, 0] * f, v[:, 1]], 1)
        n = np.maximum(np.linalg.norm(s, axis=1), 1e-6)
        g = s * ((n - d) / n)[:, None]
        g[:, 0] /= f
        move = np.zeros_like(x)
        np.add.at(move, i, -g)
        np.add.at(move, j, g)
        x += 0.5 * (move + w0 * (x0 - x)) / (deg + w0)
    return {c: (float(x[k, 1]) / 110.57, float(x[k, 0]) / (111.32 * math.cos(math.radians(20)))) for c, k in ix.items()}


class Dataset:
    def __init__(self):
        raw = read_legs()
        self.pos = locate(raw, pincodes())
        self.legs = [g for g in raw if g["a"] in self.pos and g["b"] in self.pos]
        self.dropped = len(raw) - len(self.legs)
        self.train = [g for g in self.legs if g["start"] + g["total"] < TEST_DAY * 1440]
        self.test = [g for g in self.legs if g["created"] >= TEST_DAY * 1440]

    def region(self, state: str, legs=None) -> list[dict]:
        return [g for g in (self.legs if legs is None else legs) if g["sa"] == state and g["sb"] == state]


def load(cache="artifacts/india.pkl") -> Dataset:
    p = Path(cache)
    if not p.exists():
        if not (RAW / "delhivery/delhivery_data.csv.zip").exists():
            raise SystemExit("Real data is missing. See 'Get the data' in README.md.")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(pickle.dumps(Dataset()))
    return pickle.loads(p.read_bytes())
