"""Digital twin: clone the live state, sample a future, execute a plan in it.

A rollout is closed-loop. Trucks fail inspection, unseen orders arrive, and a simple
dispatcher reacts: a failed truck's work is released, idle trucks pull from the pool,
and an idle truck takes over a queued order that is stuck behind a late truck. Everything it samples from is learned from past events.

`simulate` is a pure function of its JSON arguments. That is what lets shards run
anywhere, be retried after a pod dies, and be replayed exactly in an audit.
"""
import heapq
import math
import random

from .eta import predict, sample_ratio
from .geo import EMPTY, hour_bucket, road
from .rules import allowed
from .solver import release, serve

DAY = 1440.0


class Future:
    """All randomness of one scenario, keyed by order or truck rather than by draw
    sequence, so every candidate plan faces the same luck."""

    def __init__(self, snap, seed: int, s: int):
        self.root = f"{seed}-{s}"
        self.cache: dict = {}
        r = random.Random(self.root)
        self.new_orders = []
        dm, now = snap["demand"], snap["now"]
        if dm["templates"]:
            t, end = now, now + snap["lookahead"]
            peak = max(dm["rate"]) or 1e-9
            while True:                       # thinned Poisson arrivals
                t += r.expovariate(peak)
                if t >= end:
                    break
                if t < DAY and r.random() * peak < dm["rate"][hour_bucket(t)]:
                    p, d, ftl, lead, slack, product = r.choice(dm["templates"])
                    n = len(self.new_orders)
                    self.new_orders.append(dict(id=f"new{n}", p=p, d=d, ftl=ftl, ready=t + lead, due=t + lead + slack, created=t, product=product))

    def u(self, *key) -> float:
        if key not in self.cache:
            self.cache[key] = random.Random(f"{self.root}-{key}").random()
        return self.cache[key]

    def drive(self, snap):
        """Sampled driving minutes, in the form `serve` expects."""
        def f(a, b, t, kind, key):
            return sample_ratio(predict(snap, a, b, t, kind), self.u(key, kind != EMPTY))
        return f


def rollout(snap: dict, plan: dict, fut: Future) -> tuple[float, dict]:
    """Returns (cost, {order: minutes late})."""
    w, risk, net = snap["weights"], snap["risk"], snap["net"]
    orders = {o["id"]: o for o in snap["orders"]}
    late, empty, fees, heap, n = {}, 0.0, 0.0, [], 0
    trucks = {v["id"]: v for v in snap["trucks"]}
    queue = {k: list(plan.get(k, [])) for k in trucks}
    planned = {i for q in queue.values() for i in q}
    pool = {i for i in orders if i not in planned}
    idle, starts, ctx, wait_cost = set(), dict.fromkeys(queue, 0), {}, {}
    drive, typical, insert = fut.drive(snap), net["typical"], snap.get("recourse") == "insert"

    def usual(a, b, t, kind, _key):
        return road(net, a, b)[1] * typical[kind]

    for k, v in trucks.items():
        ctx[k] = release(snap, v, drive)
        if v["stage"] == "empty":
            empty += v["frac"] * road(net, v["a"], v["b"])[0]
        if v["order"] is not None:
            late[v["order"]] = max(0.0, ctx[k][0] - snap["active"][v["order"]]["due"])
        n += 1
        heapq.heappush(heap, (ctx[k][0], n, k))
    for o in fut.new_orders:
        n += 1
        heapq.heappush(heap, (o["created"], n, o))

    def finish(k, t, o):
        """Expected cost if truck k, free at t, does order o next."""
        c, d, fee = serve(net, (t, *ctx[k][1:]), o, usual)
        return w["empty_km"] * d + fee + w["late_min"] * max(0.0, c[0] - o["due"])

    def pull(k, t):
        """Recourse for an idle truck: cheapest pooled order it may carry, waiting included."""
        return min(((finish(k, t, orders[i]) + 0.2 * max(0.0, orders[i]["ready"] - t), str(i), i)
                    for i in pool if allowed(trucks[k], orders[i])), default=(0, "", None))[2]

    def walk(c, seq, limit=math.inf):
        """Expected cost and end state of doing `seq` from truck state c. Gives up above `limit`."""
        total = 0.0
        for i in seq:
            o = orders[i]
            c, d, fee = serve(net, c, o, usual)
            x = c[0] - o["due"]
            total += w["empty_km"] * d + fee + (w["late_min"] * x + w["late_order"] if x > 0 else 0.0)
            if total >= limit:
                break
        return total, c

    def replan(ids, t):
        """What the real engine would do next: put each loose order where it is cheapest."""
        routes = {}                              # truck -> (state, cost) before each queued order, and the total
        for i in sorted(ids, key=lambda i: (orders[i]["due"], str(i))):
            best = None
            for k, q in queue.items():
                if not allowed(trucks[k], orders[i]):
                    continue
                if k not in routes:
                    steps = [((max(t, ctx[k][0]), *ctx[k][1:]), 0.0)]
                    for j in q:
                        cost, c = walk(steps[-1][0], [j])
                        steps.append((c, steps[-1][1] + cost))
                    routes[k] = steps
                steps = routes[k]
                for p, (c, sofar) in enumerate(steps):
                    limit = math.inf if best is None else best[0] + steps[-1][1] - sofar + 1e-9
                    add = sofar + walk(c, [i, *q[p:]], limit)[0] - steps[-1][1]
                    if best is None or add < best[0] - 1e-6:
                        best = (add, k, p)
            if best is None:
                pool.add(i)
            else:
                queue[best[1]].insert(best[2], i)
                del routes[best[1]]

    def stuck(t):
        """Queued orders whose own truck will clearly be late: (cost if left alone, truck)."""
        out = []
        for j, q in queue.items():
            if q and ctx[j][0] > t and orders[q[0]]["ready"] - 60 <= t and ctx[j][0] > orders[q[0]]["ready"]:
                key = (j, q[0], ctx[j][0])
                if key not in wait_cost:
                    wait_cost[key] = finish(j, ctx[j][0], orders[q[0]])
                if wait_cost[key] > 15.0:
                    out.append((wait_cost[key], j))
        return sorted(out, reverse=True)

    while heap:
        t, _, k = heapq.heappop(heap)
        if isinstance(k, dict):              # an unseen order appears
            orders[k["id"]] = k
            if insert:
                replan([k["id"]], t)
            else:
                pool.add(k["id"])
        else:
            idle.add(k)
        spare = [] if pool else [k for k in sorted(idle) if not queue[k]]
        for c, j in stuck(t) if spare else ():
            o = orders[queue[j][0]]
            # The empty drive alone is a lower bound on the cost, so distant trucks need no closer look.
            g, k = min(((finish(k, t, o), k) for k in spare if w["empty_km"] * road(net, ctx[k][1], o["p"])[0] < c - 15.0
                        and allowed(trucks[k], o)), default=(1e18, None))
            if c - g > 15.0:                 # clearly cheaper, so hand the order over
                queue[k].append(queue[j].pop(0))
                spare.remove(k)
                if not spare:
                    break
        todo = sorted(idle)
        while todo:
            k = todo.pop(0)
            if k not in idle or (not queue[k] and not pool):
                continue
            i = queue[k][0] if queue[k] else pull(k, t)
            if i is None:
                continue
            starts[k] += 1
            idle.discard(k)
            n += 1
            if fut.u("fail", k, starts[k]) < risk["fail"][min(2, trucks[k]["age"] // 4)]:
                z = math.sqrt(-2 * math.log(max(1e-9, fut.u("r1", k, starts[k])))) * math.cos(6.28318530718 * fut.u("r2", k, starts[k]))
                loose, queue[k] = queue[k] or [i], []        # release its work to the rest of the fleet
                ctx[k] = (t + math.exp(risk["mu"] + risk["sd"] * z), *ctx[k][1:])
                if insert:
                    pool.difference_update(loose)
                    replan(loose, t)
                    todo = sorted(idle)      # work may have landed on a truck already passed over
                else:
                    pool.update(loose)
            else:
                if queue[k]:
                    queue[k].pop(0)
                else:
                    pool.discard(i)
                ctx[k], d, fee = serve(net, (t, *ctx[k][1:]), orders[i], drive)
                late[i] = max(0.0, ctx[k][0] - orders[i]["due"])
                empty += d
                fees += fee
            heapq.heappush(heap, (ctx[k][0], n, k))
    cost = w["empty_km"] * empty + fees + sum(w["late_min"] * x + w["late_order"] for x in late.values() if x > 0)
    return cost, late


def simulate(snap: dict, plans: list[dict], seed: int, lo: int, hi: int) -> list[list]:
    """Run scenarios [lo, hi) for every plan. Returns one [cost, late_order_ids] per
    plan per scenario: result[plan][scenario - lo]."""
    plans = [{int(k): q for k, q in p.items()} for p in plans]   # JSON turns int keys into strings
    active = {int(k): o for k, o in snap["active"].items()}
    snap = dict(snap, active=active, net=dict(snap["net"], cache={}), eta_cache={})    # per-call caches
    out = [[] for _ in plans]
    for s in range(lo, hi):
        fut = Future(snap, seed, s)
        for j, p in enumerate(plans):
            c, late = rollout(snap, p, fut)
            out[j].append([c, [i for i, x in late.items() if x > 0 and not isinstance(i, str)]])
    return out


def score(costs: list[float], risk_aversion: float) -> dict:
    c = sorted(costs)
    mean = sum(c) / len(c)
    tail = c[int(len(c) * 0.9):]
    cvar = sum(tail) / len(tail)
    return dict(mean=mean, cvar90=cvar, score=mean + risk_aversion * (cvar - mean))
