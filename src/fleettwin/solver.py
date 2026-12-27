"""Plan proposals: cheapest insertion and an OR-Tools routing model.

Each full-truckload order is one routing node. Travelling i -> j costs the empty
kilometres from i's drop-off to j's pickup; lateness is a soft upper bound on the
pickup time. `qi` picks which travel-time quantile to plan with, so the same solver
yields optimistic (P50) or cautious (P75, P90) plans.
"""
import random

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from .eta import predict
from .geo import CARTING, EMPTY, FTL, km, road
from .rules import REST, allowed, cleaning, elapsed

HORIZON = 14 * 24 * 60
FORBIDDEN = 1e7                  # price of giving a truck an order it may not carry


def kind_of(o) -> int:
    return FTL if o["ftl"] else CARTING


def travel(snap, a, b, t, kind, qi=2) -> float:
    return predict(snap, a, b, t, kind)[qi]


def planner(snap, qi):
    """Travel-time function for one planning quantile."""
    def f(a, b, t, kind, _key):
        return predict(snap, a, b, t, kind)[qi]
    return f


def serve(net, ctx, o, drive) -> tuple[tuple, float, float]:
    """Truck in state ctx = (free at, place, driving since rest, last product, standing since)
    does order o. `drive` gives driving minutes: a forecast for the solver, a sample for the
    twin. Returns (new ctx, empty km, cleaning fee)."""
    t, loc, duty, tank, since = ctx
    rules, p, d, ready = net["rules"], o["p"], o["d"], o["ready"]
    prep, fee = cleaning(rules, tank, o.get("product"))
    k, m = road(net, loc, p)
    t = max(t, ready - m * rules["buffer"] - prep - 15)       # leave just in time
    if t - since >= REST:
        duty = 0.0
    e, duty = elapsed(rules, drive(loc, p, t, EMPTY, o["id"]), duty)
    arrive = t + prep + e
    t = max(arrive, ready)
    if t - arrive >= REST:
        duty = 0.0
    e, duty = elapsed(rules, drive(p, d, t, kind_of(o), o["id"]), duty)
    t += e + rules["service"]
    return (t, d, duty, o.get("product"), t), k, fee


def release(snap, v, drive) -> tuple:
    """The ctx of a truck once it has finished the work it has already started."""
    now, s, rules = snap["now"], v["stage"], snap["net"]["rules"]
    if s in ("idle", "repair"):
        return (now if s == "idle" else v["until"]), v["loc"], v["duty"], v["tank"], v["since"]
    o, duty = snap["active"][v["order"]], v["duty"]
    if s == "loaded":
        e, duty = elapsed(rules, drive(v["a"], v["b"], now, kind_of(o), o["id"]), duty)
        t = now + v["frac"] * (e + v["extra"]) + v["delay"]
        return t, o["d"], duty, o.get("product"), t
    if s == "empty":
        e, duty = elapsed(rules, drive(v["a"], v["b"], now, EMPTY, o["id"]), duty)
        arrive = now + v["frac"] * (e + v["extra"]) + v["delay"]
    else:
        arrive = v["since"]
    t = max(now, arrive, o["ready"])
    if t - arrive >= REST:
        duty = 0.0
    e, duty = elapsed(rules, drive(o["p"], o["d"], t, kind_of(o), o["id"]), duty)
    t += e + rules["service"]
    return t, o["d"], duty, o.get("product"), t


class Pricer:
    """Memoised route costs. `qi` is one travel-time quantile, or several: then the cost is
    averaged over them, which prices the risk of being late instead of ignoring it."""

    def __init__(self, snap, qi=2):
        self.snap, self.orders = snap, {o["id"]: o for o in snap["orders"]}
        self.trucks = {v["id"]: v for v in snap["trucks"]}
        self.fns = [planner(snap, q) for q in (qi if isinstance(qi, (tuple, list)) else (qi,))]
        # Route -> [(truck state at its end, cost so far) per travel-time function].
        self.memo = {(k, ()): [(release(snap, v, f), 0.0) for f in self.fns] for k, v in self.trucks.items()}
        self.price: dict = {}

    def _state(self, k, seq):
        key = (k, seq)
        if key not in self.memo:
            o, w, out = self.orders[seq[-1]], self.snap["weights"], []
            extra = 0.0 if allowed(self.trucks[k], o) else FORBIDDEN
            for (ctx, c), f in zip(self._state(k, seq[:-1]), self.fns):
                ctx, empty, fee = serve(self.snap["net"], ctx, o, f)
                late = max(0.0, ctx[0] - o["due"])
                out.append((ctx, c + extra + w["empty_km"] * empty + fee + w["late_min"] * late + (w["late_order"] if late else 0)))
            self.memo[key] = out
        return self.memo[key]

    def __call__(self, k, seq) -> float:
        key = (k, seq)
        if key not in self.price:
            st = self._state(k, seq)
            self.price[key] = sum(c for _, c in st) / len(st)
        return self.price[key]

    def total(self, plan) -> float:
        return sum(self(k, tuple(plan.get(k, ()))) for k in self.trucks)

    def insert(self, plan: dict, i) -> None:
        """Put order i where it is cheapest. `plan` maps truck -> tuple of orders."""
        _, k, seq = min((self(k, q[:p] + (i,) + q[p:]) - self(k, q), k, q[:p] + (i,) + q[p:])
                        for k, q in plan.items() for p in range(len(q) + 1))
        plan[k] = seq


def repair(snap, plan=None) -> dict:
    """Local fix: keep the current plan and insert whatever is unplanned where it is cheapest."""
    price, base = Pricer(snap), plan if plan is not None else snap["plan"]
    out = {k: tuple(i for i in base.get(k, []) if i in price.orders) for k in price.trucks}
    placed = {i for q in out.values() for i in q}
    if out:
        for o in sorted((o for o in snap["orders"] if o["id"] not in placed), key=lambda o: (o["due"], o["id"])):
            price.insert(out, o["id"])
    return {k: list(q) for k, q in out.items()}


def solve(snap, qi=2, late_weight=1.0, solutions=300, warm=None) -> dict:
    """OR-Tools guided local search from a warm start. Stops on a solution count, not a
    clock, so the same snapshot always gives the same plan."""
    orders, trucks, rules = snap["orders"], snap["trucks"], snap["net"]["rules"]
    late_q = max(qi) if isinstance(qi, (tuple, list)) else qi
    if not orders or not trucks:
        return {v["id"]: [] for v in trucks}
    K, N, now = len(trucks), len(orders), snap["now"]
    starts = [release(snap, v, planner(snap, late_q)) for v in trucks]
    end = K + N
    dist = [[0] * (end + 1) for _ in range(end + 1)]
    time = [[0] * (end + 1) for _ in range(end + 1)]
    dur = []
    for o in orders:
        t = max(now, o["ready"])
        dur.append(elapsed(rules, travel(snap, o["p"], o["d"], t, kind_of(o), late_q), 0.0)[0] + rules["service"])
    for i in range(end):
        if i < K:
            t0, loc, d0, tank = starts[i][0], starts[i][1], 0.0, starts[i][3]
        else:
            t0, loc, d0, tank = max(now, orders[i - K]["ready"]) + dur[i - K], orders[i - K]["d"], dur[i - K], orders[i - K].get("product")
        for j, o in enumerate(orders):
            if i != K + j:
                prep, fee = cleaning(rules, tank, o.get("product"))
                dist[i][K + j] = round(10 * (snap["weights"]["empty_km"] * km(snap["net"], loc, o["p"]) + fee))
                time[i][K + j] = round(d0 + prep + elapsed(rules, travel(snap, loc, o["p"], t0, EMPTY, late_q), 0.0)[0])
    mgr = pywrapcp.RoutingIndexManager(end + 1, K, list(range(K)), [end] * K)
    r = pywrapcp.RoutingModel(mgr)
    r.SetArcCostEvaluatorOfAllVehicles(r.RegisterTransitMatrix(dist))
    r.AddDimension(r.RegisterTransitMatrix(time), HORIZON, HORIZON, False, "t")
    dim = r.GetDimensionOrDie("t")
    late = max(1, round(10 * snap["weights"]["late_min"] * late_weight))
    for k in range(K):
        dim.CumulVar(r.Start(k)).SetMin(int(starts[k][0]))
    for j, o in enumerate(orders):
        ix = mgr.NodeToIndex(K + j)
        dim.CumulVar(ix).SetMin(int(max(now, o["ready"])))
        dim.SetCumulVarSoftUpperBound(ix, max(0, int(o["due"] - dur[j])), late)
        ok = [k for k, v in enumerate(trucks) if allowed(v, o)]
        if 0 < len(ok) < K:
            r.VehicleVar(ix).SetValues([-1, *ok])
    p = pywrapcp.DefaultRoutingSearchParameters()
    p.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    p.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    p.solution_limit = solutions
    p.time_limit.seconds = 20      # safety net only; the solution limit is what normally binds
    r.CloseModelWithParameters(p)
    warm = warm if warm is not None else repair(snap)
    index = {o["id"]: K + j for j, o in enumerate(orders)}
    init = r.ReadAssignmentFromRoutes([[index[i] for i in warm.get(v["id"], []) if i in index] for v in trucks], True)
    sol = r.SolveFromAssignmentWithParameters(init, p) if init else r.SolveWithParameters(p)
    if sol is None:
        return warm
    out = {}
    for k, v in enumerate(trucks):
        ix, q = sol.Value(r.NextVar(r.Start(k))), []
        while not r.IsEnd(ix):
            q.append(orders[mgr.IndexToNode(ix) - K]["id"])
            ix = sol.Value(r.NextVar(ix))
        out[v["id"]] = q
    return out


def polish(snap, plan, qi=2, rounds=40, seed=0, ruin=5) -> dict:
    """Large-neighbourhood search on the true objective, which OR-Tools only approximates
    (it ignores the per-late-order fee, rest rules and time-of-day changes along a route). Each
    round removes a few orders that are close together and reinserts them where cheapest."""
    price, rng, net = Pricer(snap, qi), random.Random(seed), snap["net"]
    orders, ids = price.orders, sorted(price.orders)
    if len(ids) < 2 or not price.trucks:
        return plan
    best = {k: tuple(plan.get(k, [])) for k in price.trucks}
    total = price.total(best)
    for _ in range(rounds):
        o = orders[rng.choice(ids)]
        near = sorted(ids, key=lambda i: km(net, o["p"], orders[i]["p"]) * (0.5 + rng.random()) + abs(o["ready"] - orders[i]["ready"]) * 0.1)
        out = set(near[:ruin])
        cur = {k: tuple(i for i in q if i not in out) for k, q in best.items()}
        for i in sorted(out, key=lambda i: (orders[i]["due"], i)):
            price.insert(cur, i)
        c = price.total(cur)
        if c < total - 1e-9:
            best, total = cur, c
    return {k: list(q) for k, q in best.items()}
