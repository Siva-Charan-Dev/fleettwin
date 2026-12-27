import pytest

from fleettwin.config import EngineConfig
from fleettwin.engine import SOLVE, Engine
from fleettwin.journal import Journal
from fleettwin.policies import GreedyPolicy
from fleettwin.runner import Sim, run_day
from fleettwin.sample import region
from fleettwin.world import World

CFG = EngineConfig(scenarios=5, polish_rounds=5)


def test_stepping_with_a_clock_equals_running_to_the_end():
    _, day = region(1)
    a, b = World(day), World(day)
    run_day(a, GreedyPolicy(day.net))
    sim, t = Sim(b, GreedyPolicy(day.net)), 0.0
    while not b.done:
        t += 7.3
        sim.advance(t)
    assert a.delivered == b.delivered


def test_breakdown_on_the_road_stops_the_truck_and_delays_it_exactly():
    _, day = region(1)
    w = World(day)
    sim = Sim(w, GreedyPolicy(day.net))
    t = 0.0
    while not any(tr["status"] == "loaded" for tr in w.trucks):
        t += 5
        sim.advance(t)
    tr = next(tr for tr in w.trucks if tr["status"] == "loaded")
    order, end, before = tr["order"], tr["leg"]["end"], w._pos(tr)
    sim.inject(w.break_down(tr["id"], 90))
    assert w._pos(tr) == pytest.approx(before)
    sim.advance(t + 60)
    assert w._pos(tr) == pytest.approx(before)             # still standing
    while order not in w.delivered:
        t += 5
        sim.advance(t)
    assert w.delivered[order] == pytest.approx(end + 90)


def test_yard_breakdown_moves_the_work_and_a_new_order_is_served():
    know, day = region(2)
    w = World(day)
    sim = Sim(w, Engine(know, CFG, action=SOLVE))
    sim.advance(30)
    idle = next(tr["id"] for tr in w.trucks if tr["status"] == "idle")
    sim.inject(w.break_down(idle, 5000))
    with pytest.raises(ValueError):
        w.break_down(idle, 10)
    new = w.add_order([50.0, 8.0, "live-1"], [48.1, 11.6, "live-2"], 300, 1500)
    t = 30
    while not w.done:
        t += 30
        sim.advance(t)
    assert new in w.delivered and len(w.delivered) == len(day.orders) + 1


def test_engine_recovers_its_state_from_the_journal(tmp_path):
    know, day = region(3)
    path = str(tmp_path / "j.db")
    a = Engine(know, CFG, action=SOLVE, journal=Journal(path))
    sim = Sim(World(day), a)
    sim.advance(700)
    b = Engine(know, CFG, action=SOLVE, journal=Journal(path))         # a new process would do the same
    assert b.recovered == len(a.journal) > 20
    assert b.state.digest() == a.state.digest()


def test_both_plans_get_the_same_trouble_and_the_same_new_orders():
    from fleettwin.live import Tower
    know, day = region(4)
    t = Tower(day, know, CFG)
    t.break_down(0, 60)
    i = t.add_order((50.0, 8.0), (48.1, 11.6), 12)
    a, b = t.sim.world.orders[i], t.greedy.world.orders[i]
    assert (a["p"], a["d"], a["due"], a["mins"]) == (b["p"], b["d"], b["due"], b["mins"])
    while not (t.sim.world.done and t.greedy.world.done):
        t.advance(30)
    k = t.frame()["kpi"]
    assert k[0][1] == k[1][1] == len(day.orders) + 1


def test_live_api_controls_the_running_day():
    from fastapi.testclient import TestClient
    from fleettwin.live import LiveServer, Tower, live_app
    know, day = region(5)
    server = LiveServer(lambda: Tower(day, know, CFG))
    try:
        c = TestClient(live_app(server))
        assert "<title>" in c.get("/").text and len(c.get("/api/meta").json()["orders"]) == len(day.orders)
        assert c.post("/api/control", json={"playing": False}).status_code == 200
        t = c.get("/api/frame").json()["t"]
        assert c.get("/api/frame").json()["t"] == t
        assert c.post("/api/breakdown", json={"truck": 999}).status_code == 400
        assert c.post("/api/orders", json={"pickup": [500, 0], "drop": [48, 11]}).status_code == 400
        assert c.post("/api/orders", json={"pickup": [50, 8], "drop": [48, 11]}).json() == {"order": len(day.orders)}
        assert len(c.get("/api/frame").json()["added"]) == 1
        assert c.post("/api/control", json={"restart": True}).status_code == 200
        assert c.get("/api/frame").json()["added"] == []
    finally:
        server.close()
