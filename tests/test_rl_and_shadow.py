from fleettwin.config import CostWeights, EngineConfig
from fleettwin.engine import Engine
from fleettwin.rl import ACTIONS, FEES, FEATURES, Recorder, fit
from fleettwin.runner import run_day
from fleettwin.sample import region
from fleettwin.shadow import best_sequence, planner_plan
from fleettwin.solver import Pricer
from fleettwin.sample import snapshot
from fleettwin.world import World

CFG = EngineConfig(scenarios=5, polish_rounds=5)


def episode(seed):
    know, day = region(seed)
    w = World(day)
    rec = Recorder(seed, lambda: w.kpis(CostWeights())["cost"])
    run_day(w, Engine(know, CFG, controller=rec))
    final = w.kpis(CostWeights())["cost"]
    return rec.transitions(final), final


def test_rewards_add_up_to_the_cost_of_the_day_and_the_policy_runs():
    data = []
    for s in range(4):
        tr, final = episode(s)
        first = tr[0]
        assert len(first[0]) == len(FEATURES) and tr[-1][3] is None
        fees = sum(FEES[ACTIONS[a]] for _, a, _, _ in tr)
        assert abs(-sum(r for _, _, r, _ in tr) - fees - final) < 1e-6
        data += tr
    know, day = region(5)
    w = World(day)
    run_day(w, Engine(know, CFG, controller=fit(data, iterations=3)))
    assert len(w.delivered) == len(day.orders)


def test_dispatcher_plan_keeps_their_trucks_and_gets_the_best_order():
    know, day = region(3)
    for o in day.orders:
        o["planner"] = o["id"] % day.trucks
    snap = snapshot(3)
    plan = planner_plan(day, snap)
    assert {i: k for k, q in plan.items() for i in q} == {o["id"]: o["planner"] for o in day.orders}
    price = Pricer(snap)
    assert price(0, tuple(best_sequence(price, 0, [0, 4, 8]))) <= price(0, (8, 4, 0))
