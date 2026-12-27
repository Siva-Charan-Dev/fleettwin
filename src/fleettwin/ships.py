"""Ship arrivals: how far can the announced arrival time (ETA) be trusted?

Real data: every freight call at a Finnish port, with the last announced ETA, the moment it was
announced and the actual arrival (Fintraffic / digitraffic.fi, CC BY 4.0).

The archive keeps only the *last* ETA of a call. Earlier announcements that were later corrected
are lost, so the errors here are those of the final word, not of every announcement on the way.
"""
import csv
import gzip
import io
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .eta import QS

RAW = Path("data/raw/ships/port_calls.csv.gz")
EPOCH = datetime(2024, 1, 1, tzinfo=timezone.utc)
KINDS = {40: "ro-ro", 44: "ro-ro", 50: "container", 60: "bulk", 70: "dry cargo", 80: "tanker", 81: "tanker", 82: "tanker", 83: "tanker"}
KIND_IDS = {k: i for i, k in enumerate(sorted(set(KINDS.values())))}
CLIP = 48 * 60.0                      # an "arrival" more than two days off is a broken record or another voyage
TEST_FROM = 731.0                     # 2026-01-01, in days after EPOCH
LEADS = (3, 6, 12, 24, 48, 96)        # hours between announcement and ETA


def minutes(iso: str) -> float:
    return (datetime.fromisoformat(iso.replace("Z", "+00:00")) - EPOCH).total_seconds() / 60


def lead_bucket(minutes_ahead: float) -> int:
    return sum(minutes_ahead / 60 >= e for e in LEADS)


def load(path=RAW) -> tuple[list[dict], dict]:
    """Freight calls whose ETA was announced before the ship came in, by announcement time, and
    a count of what was left out and why."""
    out, seen = [], set()
    drop = dict.fromkeys(("no freight ship", "no ETA or arrival", "ETA written after arrival", "more than 48 h off", "second berth of a call"), 0)
    for r in csv.DictReader(io.TextIOWrapper(gzip.open(path), encoding="utf8")):
        kind = KINDS.get(int(r["vesselTypeCode"] or 0))
        if kind is None:
            drop["no freight ship"] += 1
        elif not (r["eta"] and r["etaTimestamp"] and r["ata"]):
            drop["no ETA or arrival"] += 1
        else:
            eta, said, ata = (minutes(r[k]) for k in ("eta", "etaTimestamp", "ata"))
            known = max(ata, minutes(r["ataTimestamp"])) if r["ataTimestamp"] else ata
            if said >= min(ata, eta):
                drop["ETA written after arrival"] += 1
            elif abs(ata - eta) > CLIP:
                drop["more than 48 h off"] += 1
            elif r["portCallId"] in seen:
                drop["second berth of a call"] += 1
            else:
                seen.add(r["portCallId"])
                out.append(dict(id=int(r["portCallId"]), port=r["portToVisit"], area=r["portAreaCode"], prev=r["prevPort"], kind=kind, ship=r["imoLloyds"] or r["vesselName"],
                                name=r["vesselName"], eta=eta, said=said, ata=ata, known=known, error=ata - eta))
    return sorted(out, key=lambda c: (c["said"], c["id"])), drop


class History:
    """What earlier calls say about a ship or a port. Only arrivals already reported at the moment
    of the question count, so nothing leaks from the future."""

    def __init__(self, calls):
        self.queue, self.i, self.sums = sorted(calls, key=lambda c: c["known"]), 0, {}

    def row(self, c) -> list[float]:
        while self.i < len(self.queue) and self.queue[self.i]["known"] < c["said"]:
            p, self.i = self.queue[self.i], self.i + 1
            e = max(-720.0, min(720.0, p["error"]))
            for key in ("all", ("ship", p["ship"]), ("port", p["port"]), ("berth", p["port"], p["area"])):
                s = self.sums.setdefault(key, [0, 0.0, 0.0])
                s[0], s[1], s[2] = s[0] + 1, s[1] + e, s[2] + abs(e)
        n0, m0, a0 = self.sums.get("all", (0, 0.0, 0.0))
        mean, dev, out = m0 / max(1, n0), a0 / max(1, n0), []
        for key in (("ship", c["ship"]), ("port", c["port"]), ("berth", c["port"], c["area"])):
            n, m, a = self.sums.get(key, (0, 0.0, 0.0))
            out += [(m + 8 * mean) / (n + 8), (a + 8 * dev) / (n + 8)]        # shrunk towards the average ship
        return out + [math.log1p(self.sums.get(("ship", c["ship"]), (0,))[0])]


def features(calls) -> np.ndarray:
    h, rows = History(calls), []
    for c in calls:                                    # already in order of announcement
        day = c["eta"] / 1440
        rows.append([math.log(max(5.0, c["eta"] - c["said"])), KIND_IDS[c["kind"]], (c["eta"] / 60) % 24, int(day) % 7,
                     math.sin(2 * math.pi * day / 365.25), math.cos(2 * math.pi * day / 365.25), (c["eta"] % 60 == 0), *h.row(c)])
    return np.array(rows, dtype=float)


def pinball(y, q, level) -> float:
    d = y - q
    return float(np.mean(np.maximum(level * d, (level - 1) * d)))


class TrustEta:
    """Takes the announcement at its word."""
    name = "announced ETA"

    def fit(self, X, y, calls):
        return self

    def predict(self, X, calls):
        return np.zeros((len(calls), len(QS)))


class LeadTable:
    """Historical error quantiles by how long ahead the ETA was announced. Hard to beat, easy to explain."""
    name = "table by notice"

    def fit(self, X, y, calls):
        b = np.array([lead_bucket(c["eta"] - c["said"]) for c in calls])
        self.table = {k: np.quantile(y[b == k], QS) if (b == k).sum() >= 30 else np.quantile(y, QS) for k in range(len(LEADS) + 1)}
        return self

    def predict(self, X, calls):
        return np.array([self.table[lead_bucket(c["eta"] - c["said"])] for c in calls])


class Learned:
    """Gradient-boosted quantiles, then shifted on the newest fifth of the training calls."""
    name = "learned model"

    def fit(self, X, y, calls):
        from sklearn.ensemble import HistGradientBoostingRegressor
        cut = int(len(y) * 0.8)
        self.models = [HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=200, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=60,
                                                     l2_regularization=1.0, categorical_features=[1], random_state=0).fit(X[:cut], y[:cut]) for q in QS]
        raw = self._raw(X[cut:])
        self.shift = np.array([np.quantile(y[cut:] - raw[:, i], q) for i, q in enumerate(QS)])
        return self

    def _raw(self, X):
        return np.column_stack([m.predict(X) for m in self.models])

    def predict(self, X, calls):
        return np.maximum.accumulate(self._raw(X) + self.shift, axis=1)


def split(calls):
    """Trained on calls already reported before 2026, tested on calls announced in 2026."""
    t = TEST_FROM * 1440
    return [i for i, c in enumerate(calls) if c["known"] < t], [i for i, c in enumerate(calls) if c["said"] >= t]
