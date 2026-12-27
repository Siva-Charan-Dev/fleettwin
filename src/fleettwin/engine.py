"""Decision engine: turn events into snapshots, propose plans, stress-test them, pick one."""
import math
import time

from .config import EngineConfig
from .executor import InlineExecutor
from .geo import HOUR_BUCKETS, hour_bucket
from .solver import polish, repair, solve, travel
from .state import MATERIAL, FleetState
from .twin import score

HOLD, REPAIR, SOLVE, HEDGE, FULL = "hold", "repair", "solve", "hedge", "full"
SPREAD = (1, 2, 3, 4)            # quantiles a hedged plan is priced over: P25, P50, P75, P90


class Knowledge:
    """Everything learned from past events: travel times, failure rates, demand."""

    def __init__(self, eta, net, risk, demand):
        self.eta, self.net, self.risk, self.demand = eta, net, risk, demand

    @staticmethod
    def learn(eta, net, states: list[FleetState]) -> "Knowledge":
        n, bad, rep, rate, tmpl = [0] * 3, [0] * 3, [], [0.0] * HOUR_BUCKETS, []
        for s in states:
            for age, failed, est in s.inspections.values():
                b = min(2, age // 4)
                n[b] += 1
                bad[b] += failed
                if failed:
                    rep.append(math.log(est))
            for o in s.orders.values():
                if o["created"] > 1:
                    rate[hour_bucket(o["created"])] += 1 / len(states) / (1440 / HOUR_BUCKETS)
                    tmpl.append([o["p"], o["d"], o["ftl"], o["ready"] - o["created"], o["due"] - o["ready"], o.get("product")])
        prior = (sum(bad) + 1) / (sum(n) + 20)
        mu = sum(rep) / len(rep) if rep else math.log(150)
        sd = math.sqrt(sum((x - mu) ** 2 for x in rep) / len(rep)) if rep else 0.5
        return Knowledge(eta, net, dict(fail=[(b + 20 * prior) / (m + 20) for b, m in zip(bad, n)], mu=mu, sd=sd),
                         dict(rate=rate, templates=tmpl[:: max(1, len(tmpl) // 200)]))


def traffic_bias(state: FleetState, know) -> float:
    """Today's traffic against the model: shrunken mean log residual of finished legs."""
    s = n = 0.0
    fake = dict(eta=know.eta.served(), net=know.net, bias=1.0)
    for g in (state.legs[i] for i in sorted(state.legs)):
        if g["mins"] > 0:
            r = math.log(g["minutes"] / travel(fake, g["a"], g["b"], g["start"], g["kind"]))
            s, n = s + max(-0.4, min(0.4, r)), n + 1
    return math.exp(s / (n + 20))


def snapshot(state: FleetState, know: Knowledge, plan: dict, now: float, cfg: EngineConfig) -> dict:
    """Plain JSON: the full input of a decision, and the only thing workers receive."""
    trucks = [v for v in state.truck_views(now) if v["order"] is None or v["order"] in state.orders]
    opens = state.open_orders()
    ids = {o["id"] for o in opens}
    return dict(now=now, trucks=trucks, orders=opens,
                active={v["order"]: state.orders[v["order"]] for v in trucks if v["order"] is not None},
                plan={k: [i for i in q if i in ids] for k, q in plan.items()},
                eta=know.eta.served(), net=know.net, bias=round(traffic_bias(state, know), 4), risk=know.risk, demand=know.demand,
                lookahead=cfg.lookahead, recourse=cfg.recourse, weights=vars(cfg.weights))


def propose(snap: dict, action: str, conf: dict) -> dict[str, dict]:
    keep = repair(snap)

    def plan(qi, late_weight):
        return polish(snap, solve(snap, qi, late_weight, conf["solutions"], keep), qi, conf["rounds"])

    if action == REPAIR:
        return {"keep": keep}
    if action == SOLVE:
        return {"solver_p50": plan(2, 1.0)}
    if action == HEDGE:
        return {"hedged": plan(SPREAD, 1.0)}
    return {"solver_p50": plan(2, 1.0), "keep": keep, "solver_p75": plan(3, 1.0), "solver_p90": plan(4, 1.5),
            "hedged": plan(SPREAD, 1.0)}


def choose(cands) -> int:
    """Best robust score wins; on a tie the earlier proposal does, which is the plain solver's plan."""
    return min(range(len(cands)), key=lambda i: cands[i]["score"])


def conf_of(cfg: EngineConfig) -> dict:
    """The settings a decision depends on, as stored in the audit log."""
    return dict(solutions=cfg.solver_solutions, rounds=cfg.polish_rounds, scenarios=cfg.scenarios, risk_aversion=cfg.risk_aversion)


def decide(snap, action, conf: dict, seed: int, executor=None) -> dict:
    """Pure function of its arguments, which is what makes decisions replayable."""
    plans = propose(dict(snap, net=dict(snap["net"], cache={}), eta_cache={}), action, conf)
    if len(plans) == 1:
        name, plan = next(iter(plans.items()))
        return dict(candidates=[dict(name=name, plan=plan)], chosen=name, plan=plan, p_late={})
    unique: list = []                        # [name, plan, all names that proposed it]
    for name, plan in plans.items():         # identical plans are simulated once
        twin = next((u for u in unique if u[1] == plan), None)
        if twin:
            twin[2].append(name)
        else:
            unique.append([name, plan, [name]])
    res = (executor or InlineExecutor()).run(snap, [u[1] for u in unique], seed, conf["scenarios"])
    cands = []
    for (name, plan, also), rows in zip(unique, res):
        s = score([c for c, _ in rows], conf["risk_aversion"])
        cands.append(dict(name=name, also=also, plan=plan, **{k: round(v, 3) for k, v in s.items()}))
    best = choose(cands)
    p_late: dict = {}
    for _, ids in res[best]:
        for i in ids:
            p_late[i] = p_late.get(i, 0) + 1 / conf["scenarios"]
    return dict(candidates=cands, chosen=cands[best]["name"], plan=cands[best]["plan"], p_late=p_late)


class Engine:
    def __init__(self, know: Knowledge, cfg=EngineConfig(), action=FULL, executor=None, audit=None,
                 seed=0, shadow=False, controller=None, journal=None):
        self.know, self.cfg, self.action, self.audit = know, cfg, action, audit
        self.executor, self.seed, self.shadow, self.controller = executor, seed, shadow, controller
        self.state = FleetState(know.net["typical"])
        self.last, self.pending, self.n = -1e9, [], 0
        self.latency: list[float] = []
        self.chosen: dict[str, int] = {}
        self.actions: dict[str, int] = {}
        self.risk_pred: dict[int, float] = {}
        self.decisions: list[dict] = []
        self.journal, self.recovered = journal, 0
        if journal is not None:
            for _, _, e in journal.read():       # rebuild the live state after a restart
                self.state.apply(e)
                self.recovered += 1
            self.n = len(audit) if audit is not None else 0      # keep decision seeds unique

    def on_events(self, now, events, plan) -> dict | None:
        if self.journal is not None and events:
            self.journal.append(now, events)     # durable first, then act
        for e in events:
            if self.state.apply(e) and e.type in MATERIAL:
                if e.type != "delay_reported" or e.data["est"] >= self.cfg.material_delay:
                    self.pending.append(e.type)
        wait = now - self.last
        if not ((self.pending and wait >= self.cfg.debounce) or wait >= self.cfg.heartbeat):
            return None
        if not self.state.open_orders() or not self.state.activity:
            return None
        return self.replan(now, plan)

    def replan(self, now, plan) -> dict | None:
        t0 = time.perf_counter()
        snap = snapshot(self.state, self.know, plan, now, self.cfg)
        action = self.controller.act(snap, self.pending, now - self.last) if self.controller else self.action
        triggers, self.pending, self.last = self.pending, [], now
        self.actions[action] = self.actions.get(action, 0) + 1
        if action == HOLD:
            return None
        self.n += 1
        seed = self.seed * 100_003 + self.n
        conf = conf_of(self.cfg)
        d = decide(snap, action, conf, seed, self.executor)
        self.latency.append(time.perf_counter() - t0)
        self.chosen[d["chosen"]] = self.chosen.get(d["chosen"], 0) + 1
        for o in snap["orders"]:             # last forecast made at least 2 h before the deadline
            if action == FULL and o["due"] - now >= 120:
                self.risk_pred[o["id"]] = d["p_late"].get(o["id"], 0.0)
        self.decisions.append(dict(now=now, triggers=triggers, action=action, chosen=d["chosen"], plan=d["plan"],
                                   scores={c["name"]: c.get("score") for c in d["candidates"]},
                                   latency=self.latency[-1], open=len(snap["orders"])))
        if self.audit is not None:
            self.audit.append(dict(time=now, mode="shadow" if self.shadow else "live", action=action, triggers=triggers,
                                   model=self.know.eta.version, config=conf, seed=seed, snapshot=snap,
                                   candidates=d["candidates"], chosen=d["chosen"], latency=round(self.latency[-1], 4)))
        return d["plan"]
