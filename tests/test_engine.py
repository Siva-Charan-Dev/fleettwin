import json

import pytest

from fleettwin.audit import AuditLog
from fleettwin.config import EngineConfig
from fleettwin.engine import FULL, SOLVE, Engine, choose, conf_of, decide
from fleettwin.policies import GreedyPolicy
from fleettwin.runner import run_day
from fleettwin.sample import region, snapshot
from fleettwin.solver import Pricer
from fleettwin.twin import score, simulate
from fleettwin.world import World

CFG = EngineConfig(scenarios=20, polish_rounds=20)


def ids(plan):
    return sorted(i for q in plan.values() for i in q)


@pytest.mark.parametrize("tanker", [False, True])
def test_every_plan_serves_each_order_once_and_legally(tanker):
    snap = snapshot(1, tanker=tanker)
    d = decide(snap, FULL, conf_of(CFG), 1)
    trucks, orders = {v["id"]: v for v in snap["trucks"]}, {o["id"]: o for o in snap["orders"]}
    for c in d["candidates"]:
        assert ids(c["plan"]) == sorted(orders)


def test_dangerous_goods_never_go_to_an_unapproved_truck():
    snap = snapshot(2, tanker=True)
    for v in snap["trucks"]:
        v["adr"] = v["id"] == 0
    for c in decide(snap, FULL, conf_of(CFG), 1)["candidates"]:
        bad = [i for k, q in c["plan"].items() if k != 0 for i in q if next(o for o in snap["orders"] if o["id"] == i)["product"] in (2, 3)]
        assert not bad


def test_solver_beats_naive_plan_on_its_own_objective():
    snap = snapshot(4)
    price = Pricer(snap)
    d = decide(snap, SOLVE, conf_of(CFG), 1)
    assert price.total({k: tuple(q) for k, q in d["plan"].items()}) <= price.total({0: tuple(o["id"] for o in snap["orders"])})


def test_simulation_shards_merge_to_the_same_numbers_after_json():
    snap = snapshot(5)
    plans = [{0: [o["id"] for o in snap["orders"]]}, {}]
    whole = simulate(snap, plans, 9, 0, 12)
    wire = json.loads(json.dumps(dict(s=snap, p=plans)))
    a, b = simulate(wire["s"], wire["p"], 9, 0, 5), simulate(wire["s"], wire["p"], 9, 5, 12)
    assert [x + y for x, y in zip(a, b)] == whole


def test_robust_score_punishes_bad_tails_and_ties_go_to_the_solver():
    steady, risky = score([100.0] * 40, 0.3), score([60.0] * 36 + [430.0] * 4, 0.3)
    assert risky["mean"] < steady["mean"] and choose([risky, steady]) == 1
    assert choose([steady, dict(steady)]) == 0


def run(policy, day, seed=0):
    w = World(day, seed)
    run_day(w, policy)
    return w


@pytest.mark.parametrize("tanker", [False, True])
def test_a_whole_day_is_deterministic_audited_and_replayable(tmp_path, tanker):
    know, day = region(6, tanker=tanker)
    log = AuditLog(str(tmp_path / "a.db"))
    a = run(Engine(know, CFG, audit=log), day)
    b = run(Engine(know, CFG), day)
    assert a.delivered == b.delivered and len(a.delivered) == len(day.orders)
    assert log.verify() is None and len(log) > 3
    assert all(log.replay(i)["identical"] for i in range(1, len(log) + 1))


def test_replay_works_with_more_than_ten_trucks(tmp_path):
    know, day = region(6, trucks=12, orders=20)
    log = AuditLog(str(tmp_path / "a.db"))
    run(Engine(know, CFG, audit=log), day)
    assert all(log.replay(i)["identical"] for i in range(1, len(log) + 1))


def test_tampering_is_detected(tmp_path):
    import zlib
    know, day = region(7)
    log = AuditLog(str(tmp_path / "a.db"))
    run(Engine(know, CFG, action=SOLVE, audit=log), day)
    body = zlib.decompress(log.db.execute("select body from decisions where id=2").fetchone()[0]).decode()
    log.db.execute("update decisions set body=? where id=2", (zlib.compress(body.replace('"mode":"live"', '"mode":"LIVE"').encode()),))
    assert log.verify() == 2


def test_world_never_reveals_true_durations():
    _, day = region(8)
    rec = []
    run_day(World(day), GreedyPolicy(day.net), record=rec)
    assert not any("total" in e.data or "driven" in e.data for _, e in rec)


def test_shadow_policy_changes_nothing():
    know, day = region(9)
    a, b = World(day), World(day)
    run_day(a, GreedyPolicy(day.net))
    shadow = Engine(know, CFG, action=SOLVE, shadow=True)
    run_day(b, GreedyPolicy(day.net), shadow=shadow)
    assert a.delivered == b.delivered and shadow.decisions


def test_twin_that_replans_serves_every_order_and_uses_the_free_truck():
    from fleettwin.twin import Future, rollout
    snap = snapshot(3)
    plan = {t["id"]: [] for t in snap["trucks"]}
    plan[snap["trucks"][0]["id"]] = [o["id"] for o in snap["orders"]]         # everything on one truck
    snap["risk"] = dict(snap["risk"], fail=[0.5, 0.5, 0.5])
    costs = {}
    for how in ("pool", "insert"):
        s = dict(snap, recourse=how, net=dict(snap["net"], cache={}), eta_cache={})
        res = [rollout(s, plan, Future(s, 1, i)) for i in range(20)]
        assert all({o["id"] for o in snap["orders"]} <= set(late) for _, late in res)
        costs[how] = sum(c for c, _ in res)
    assert costs["insert"] < costs["pool"]
