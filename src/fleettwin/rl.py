"""Stretch goal: learn when and how hard to replan.

Fitted Q iteration (offline, batch RL) over the engine's own actions: hold, repair, solve,
full. Reward is minus the cost that lands between two decisions (empty km, lateness) minus a
fee per action standing in for compute and for disturbing drivers. Episodes come from
replaying training days with random behaviour policies.
"""
import random

import numpy as np
from sklearn.ensemble import ExtraTreesRegressor

from .engine import FULL, HOLD, REPAIR, SOLVE
from .solver import Pricer

ACTIONS = (HOLD, REPAIR, SOLVE, FULL)
FEES = {HOLD: 0.0, REPAIR: 1.0, SOLVE: 5.0, FULL: 15.0}
FEATURES = ("hour", "open orders", "unplanned", "idle trucks", "new orders", "failures", "delays", "minutes since", "planned cost", "due soon")


def features(snap, pending, since) -> list[float]:
    price, now = Pricer(snap), snap["now"]
    plan = {k: tuple(i for i in snap["plan"].get(k, ()) if i in price.orders) for k in price.trucks}
    planned = sum(map(len, plan.values()))
    return [now / 60, len(price.orders), len(price.orders) - planned, sum(v["stage"] == "idle" for v in snap["trucks"]),
            pending.count("order_created"), pending.count("inspection_failed"), pending.count("delay_reported"), min(since, 240.0),
            min(price.total(plan), 2e4), sum(o["ready"] - now < 120 for o in snap["orders"])]


class Recorder:
    """Behaviour policy: a random preference over actions per episode, logged with running cost."""

    def __init__(self, seed, cost_so_far):
        self.rng = random.Random(f"behave-{seed}")
        self.weights = [self.rng.random() ** 2 + 0.05 for _ in ACTIONS]
        self.cost, self.log = cost_so_far, []

    def act(self, snap, pending, since) -> str:
        a = self.rng.choices(range(len(ACTIONS)), self.weights)[0]
        self.log.append((features(snap, pending, since), a, self.cost()))
        return ACTIONS[a]

    def transitions(self, final_cost) -> list[tuple]:
        """(state, action, reward, next state or None)."""
        out = []
        for n, (x, a, c) in enumerate(self.log):
            nxt = self.log[n + 1] if n + 1 < len(self.log) else None
            out.append((x, a, -((nxt[2] if nxt else final_cost) - c) - FEES[ACTIONS[a]], nxt[0] if nxt else None))
        return out


class QPolicy:
    """Greedy in the learned Q."""

    def __init__(self, model):
        self.model = model

    def act(self, snap, pending, since) -> str:
        x = features(snap, pending, since)
        q = self.model.predict(_design([x] * len(ACTIONS), range(len(ACTIONS))))
        return ACTIONS[int(np.argmax(q))]


def _design(xs, acts):
    xs, one = np.asarray(xs, float), np.zeros((len(xs), len(ACTIONS)))
    one[np.arange(len(xs)), list(acts)] = 1
    return np.hstack([xs, one])


def fit(data: list[tuple], iterations=25, gamma=0.99, seed=0, clip=3000.0) -> QPolicy:
    """`clip` bounds single-step rewards: lateness is heavy-tailed and a few days would drown the rest."""
    x = _design([d[0] for d in data], [d[1] for d in data])
    r = np.clip([d[2] for d in data], -clip, 0)
    live = np.array([d[3] is not None for d in data])
    nxt = [d[3] for d in data if d[3] is not None]
    nx = np.vstack([_design(nxt, [a] * len(nxt)) for a in range(len(ACTIONS))])
    y = r
    for _ in range(iterations):
        m = ExtraTreesRegressor(60, min_samples_leaf=25, max_features=0.6, n_jobs=1, random_state=seed).fit(x, y)
        y = r.copy()
        y[live] += gamma * m.predict(nx).reshape(len(ACTIONS), -1).max(0)
    m.n_jobs = 1
    return QPolicy(m)
