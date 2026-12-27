"""Probabilistic travel times learned from real trips.

Two real targets share one model. A loaded leg takes its door-to-door scan time
(driving plus dwell at both ends); an empty leg takes driving time only. Gradient-
boosted quantile regression predicts log(actual / routing-engine minutes), a conformal
shift on the most recent training legs fixes coverage, and the result is compiled into
a lookup table so the twin can sample millions of legs from plain JSON.
"""
import copy
import hashlib
import json
import math

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from .geo import CARTING, EMPTY, FTL, HOUR_BUCKETS, MIN_BUCKETS, hour_bucket, min_bucket, road

QS = (0.1, 0.25, 0.5, 0.75, 0.9)
NQ = len(QS)
MIN_MID = (12.0, 20.0, 32.0, 53.0, 100.0, 300.0)
CLASSES = 6                      # centres grouped by how slow they are to leave / reach


def samples(leg) -> list[tuple]:
    """(kind, start, a, b, routing minutes, actual minutes) for both targets of one trip leg."""
    return [(FTL if leg["ftl"] else CARTING, leg["start"], leg["a"], leg["b"], leg["mins"], leg["total"]),
            (EMPTY, leg["start"], leg["a"], leg["b"], leg["mins"], leg["drive"])]


def cell(kind, h, mb, ca, cb) -> int:
    return ((((kind * HOUR_BUCKETS + h) * MIN_BUCKETS + mb) * CLASSES + ca) * CLASSES + cb) * NQ


def _centre_classes(rows, y, side):
    """Shrunken mean residual per centre, cut into CLASSES groups. Unseen centres get the middle."""
    kind_mean = {k: float(np.mean([v for r, v in zip(rows, y) if r[0] == k])) for k in {r[0] for r in rows}}
    acc: dict = {}
    for r, v in zip(rows, y):
        t = acc.setdefault(r[side], [0.0, 0])
        t[0] += v - kind_mean[r[0]]
        t[1] += 1
    eff = {c: s / (n + 10) for c, (s, n) in acc.items()}
    edges = np.quantile(sorted(eff.values()), np.linspace(0, 1, CLASSES + 1)[1:-1])
    return {c: int(np.searchsorted(edges, e)) for c, e in eff.items()}


class EtaModel:
    def __init__(self, legs: list[dict], seed: int = 0):
        """`legs` must be in time order: the newest fifth is held out for calibration."""
        cut = int(len(legs) * 0.8)
        fit, cal = ([x for g in part for x in samples(g)] for part in (legs[:cut], legs[cut:]))
        yf, yc = (np.array([math.log(r[5] / r[4]) for r in part]) for part in (fit, cal))
        self.src, self.dst = _centre_classes(fit, yf, 2), _centre_classes(fit, yf, 3)
        xf, xc = self._x(fit), self._x(cal)
        self.models, self.shift = [], []
        for q in QS:
            m = HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=120, learning_rate=0.08,
                                              max_leaf_nodes=15, min_samples_leaf=40, categorical_features=[0],
                                              early_stopping=False, random_state=seed).fit(xf, yf)
            r = yc - m.predict(xc)
            self.models.append(m)
            self.shift.append([float(np.quantile(r[xc[:, 0] == k], q)) for k in (EMPTY, CARTING, FTL)])
        self._publish()

    def _publish(self):
        self.table = self._compile()
        self.version = hashlib.sha256(json.dumps(self.table).encode()).hexdigest()[:12]

    def recalibrated(self, legs: list[dict]) -> "EtaModel":
        """Same learned structure, quantiles re-centred on `legs`. A few hundred trips are enough
        for this, where retraining from scratch would need thousands."""
        new, rows = copy.copy(self), [x for g in legs for x in samples(g)]
        y, x = np.array([math.log(r[5] / r[4]) for r in rows]), self._x(rows)
        new.shift = [list(s) for s in self.shift]
        for i, (q, m) in enumerate(zip(QS, self.models)):
            res = y - m.predict(x)
            for k in (EMPTY, CARTING, FTL):
                if (x[:, 0] == k).sum() >= 50:
                    new.shift[i][k] = float(np.quantile(res[x[:, 0] == k], q))
        new._publish()
        return new

    def classes(self, a, b):
        mid = CLASSES // 2
        return self.src.get(a, mid), self.dst.get(b, mid)

    def _x(self, rows):
        return np.array([[k, hour_bucket(t), math.log(MIN_MID[min_bucket(m)]), *self.classes(a, b)]
                         for k, t, a, b, m, _ in rows], float)

    def _compile(self) -> list[float]:
        x = np.array([[k, h, math.log(MIN_MID[mb]), ca, cb] for k in (EMPTY, CARTING, FTL) for h in range(HOUR_BUCKETS)
                      for mb in range(MIN_BUCKETS) for ca in range(CLASSES) for cb in range(CLASSES)], float)
        sh = np.array(self.shift)[:, x[:, 0].astype(int)]
        p = np.stack([m.predict(x) for m in self.models]) + sh
        p = np.exp(np.maximum.accumulate(p, axis=0)).T          # quantiles must not cross
        return [round(float(v), 4) for v in p.ravel()]

    def served(self) -> dict:
        """Everything a stateless worker needs to predict."""
        return dict(table=self.table, src=self.src, dst=self.dst)

    def ratios(self, row) -> list[float]:
        k, t, a, b, m, _ = row
        c = cell(k, hour_bucket(t), min_bucket(m), *self.classes(a, b))
        return self.table[c:c + NQ]


def predict(snap, a, b, t, kind) -> list[float]:
    """Minutes at each quantile in QS for driving a -> b, leaving at t."""
    cache, key = snap.get("eta_cache"), (a[2], b[2], int(t // 180) % HOUR_BUCKETS, kind)
    if cache is not None and key in cache:
        return cache[key]
    e, m, mid = snap["eta"], road(snap["net"], a, b)[1], CLASSES // 2
    c = cell(kind, hour_bucket(t), min_bucket(m), e["src"].get(a[2], mid), e["dst"].get(b[2], mid))
    m *= snap["bias"]
    out = [m * v for v in e["table"][c:c + NQ]]
    if cache is not None:
        cache[key] = out
    return out


def sample_ratio(q: list[float], u: float) -> float:
    """Inverse CDF through the predicted quantiles, with an exponential upper tail."""
    if u >= 0.9:
        return q[4] + (q[4] - q[3]) * math.log(0.1 / max(1e-4, 1 - u)) / math.log(2.5)
    if u <= 0.1:
        return max(0.6 * q[0], q[0] - (q[1] - q[0]) * math.log(0.1 / max(1e-4, u)) / math.log(2.5))
    for i in range(4):
        if u <= QS[i + 1]:
            return q[i] + (q[i + 1] - q[i]) * (u - QS[i]) / (QS[i + 1] - QS[i])
    return q[4]


def evaluate(model, legs) -> dict:
    """Accuracy of the served table on real legs, per target."""
    out = {}
    for name, pick in (("door_to_door", 0), ("driving", 1)):
        rows = [samples(g)[pick] for g in legs]
        y = np.array([r[5] for r in rows])
        p = np.array([r[4] * np.array(model.ratios(r)) for r in rows])
        pin = [float(np.mean(np.maximum(q * (y - p[:, i]), (q - 1) * (y - p[:, i])))) for i, q in enumerate(QS)]
        out[name] = dict(n=len(y), mae=float(np.mean(np.abs(y - p[:, 2]))), pinball=float(np.mean(pin)),
                         cover50=float(np.mean(y <= p[:, 2])), cover90=float(np.mean(y <= p[:, 4])),
                         interval80=float(np.mean((y >= p[:, 0]) & (y <= p[:, 4]))))
    return out


class DriftMonitor:
    """Champion / challenger retraining on a stream of finished legs.

    Drift is declared when, over the last `window` legs, door-to-door P90 coverage leaves
    [0.86, 0.94] or P50 coverage leaves [0.43, 0.57]. Two challengers learn from the recent
    window: the champion recalibrated, and a model trained from scratch. The better one is
    promoted only if it beats the champion's pinball loss on newer legs neither has seen.
    """

    def __init__(self, model: EtaModel, window=800, holdout=300):
        self.model, self.window, self.holdout = model, window, holdout
        self.recent: list[dict] = []
        self.hits: list[tuple] = []
        self.log: list[dict] = []
        self.cooldown = 0

    def observe(self, legs: list[dict], tag=None) -> bool:
        for g in legs:
            r = samples(g)[0]
            q = self.model.ratios(r)
            self.recent.append(g)
            self.hits.append((r[5] <= q[2] * r[4], r[5] <= q[4] * r[4]))
        self.recent, self.hits = self.recent[-self.window - self.holdout:], self.hits[-self.window:]
        self.cooldown -= len(legs)
        if len(self.hits) < self.window or self.cooldown > 0:
            return False
        c50, c90 = np.mean(self.hits, axis=0)
        if 0.86 <= c90 <= 0.94 and 0.43 <= c50 <= 0.57:
            return False
        hold = self.recent[-self.holdout:]
        recent = self.recent[-self.window - self.holdout:-self.holdout]
        rivals = dict(recalibrated=self.model.recalibrated(recent), retrained=EtaModel(recent))
        loss = {k: evaluate(m, hold)["door_to_door"]["pinball"] for k, m in dict(champion=self.model, **rivals).items()}
        best = min(rivals, key=loss.get)
        won = loss[best] < loss["champion"]
        self.log.append(dict(tag=tag, cover50=float(c50), cover90=float(c90), loss=loss, promoted=best if won else None))
        self.cooldown = self.window // 2
        if won:
            self.model, self.hits = rivals[best], []
        return won
