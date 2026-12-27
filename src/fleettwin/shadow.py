"""Shadow mode against the forwarder's real dispatchers (Germany only).

For each real day the engine gets the same orders and trucks the dispatchers had and
recommends a plan. Nothing is executed. The dispatchers' side is their recorded truck for
every order. The export does not record the order within a truck's day, so the best sequence
is worked out for them, once for lowest cost and once for the fewest possible empty km. The
second is the hardest version of the dispatchers to beat on kilometres.

Read the gap with care: dispatchers know things the export does not hold (trailers, customer
habits, driver wishes), so part of it may not be reachable in practice.
"""
import random
from itertools import permutations

from .config import EngineConfig
from .engine import FULL, conf_of, decide, snapshot
from .events import Event
from .executor import InlineExecutor
from .solver import Pricer, planner, release, serve
from .state import FleetState
from .twin import score


def morning_state(day) -> FleetState:
    """The day's full order book and every truck where it really ended its previous trip."""
    s = FleetState(day.net["typical"])
    for k, loc in enumerate(day.starts):
        s.apply(Event(f"truck{k}-1", "truck_available", 0.0, 1, k, None, dict(loc=loc, age=5, duty=0.0, tank=None, since=0.0)))
    for o in day.orders:
        data = {f: o[f] for f in ("p", "d", "ftl", "ready", "due", "mins")}
        s.apply(Event(f"orders-{o['id']}", "order_created", 0.0, o["id"], None, o["id"], data))
    return s


def best_sequence(price: Pricer, k, ids, rounds=400) -> list:
    if len(ids) <= 6:
        return list(min(permutations(sorted(ids)), key=lambda q: price(k, q)))
    rng, seq = random.Random(0), ()
    for i in sorted(ids):
        seq = min((seq[:p] + (i,) + seq[p:] for p in range(len(seq) + 1)), key=lambda q: price(k, q))
    for _ in range(rounds):
        out = rng.sample(seq, 2)
        q = tuple(i for i in seq if i not in out)
        for i in out:
            q = min((q[:p] + (i,) + q[p:] for p in range(len(q) + 1)), key=lambda q: price(k, q))
        if price(k, q) < price(k, seq):
            seq = q
    return list(seq)


def planner_plan(day, snap, km_only=False) -> dict:
    """Their trucks, our best sequence: lowest total cost, or lowest empty km whatever the lateness."""
    price = Pricer(dict(snap, weights=dict(empty_km=1.0, late_min=0.0, late_order=0.0)) if km_only else snap)
    return {k: best_sequence(price, k, [o["id"] for o in day.orders if o["planner"] == k]) for k in price.trucks}


def describe(snap, plan) -> dict:
    """Empty km and expected lateness of a plan at median travel times."""
    orders, f = {o["id"]: o for o in snap["orders"]}, planner(snap, 2)
    empty = late = n = 0
    for v in snap["trucks"]:
        ctx = release(snap, v, f)
        for i in plan.get(v["id"], []):
            ctx, k, _ = serve(snap["net"], ctx, orders[i], f)
            x = max(0.0, ctx[0] - orders[i]["due"])
            empty, late, n = empty + k, late + x, n + (x > 0)
    return dict(empty_km=empty, late_min=late, late_orders=n)


def compare(know, day, cfg=EngineConfig(), audit=None, executor=None) -> dict:
    snap = snapshot(morning_state(day), know, {}, 0.0, cfg)
    snap["lookahead"] = 0.0                       # the whole order book is already known
    conf, human = conf_of(cfg), planner_plan(day, snap)
    d = decide(snap, FULL, conf, day.day, executor)
    # Same futures for both plans, so the difference is not luck.
    h, e = (executor or InlineExecutor()).run(snap, [human, d["plan"]], 10_000 + day.day, cfg.scenarios)
    owner = {i: k for k, q in d["plan"].items() for i in q}
    out = dict(day=day.day, orders=len(day.orders), trucks=day.trucks, loaded_km=sum(snap["net"]["pairs"][o["p"][2] + ">" + o["d"][2]][0] for o in day.orders),
               same_truck=sum(owner[o["id"]] == o["planner"] for o in day.orders) / len(day.orders),
               human=dict(describe(snap, human), twin_cost=score([c for c, _ in h], 0.0)["mean"]),
               human_km_only=describe(snap, planner_plan(day, snap, km_only=True)),
               engine=dict(describe(snap, d["plan"]), twin_cost=score([c for c, _ in e], 0.0)["mean"]), chosen=d["chosen"])
    if audit is not None:
        out["decision"] = audit.append(dict(time=0.0, mode="shadow", action=FULL, triggers=["morning"], model=know.eta.version, config=conf,
                                            seed=day.day, snapshot=snap, candidates=d["candidates"], chosen=d["chosen"], human_plan=human))
    return out
