import numpy as np
import pytest

from fleettwin.booking import HANDLING, HAULIERS, HOUR, Engine, Rule, futures, knows_all, on_arrival, simulate, slot_costs
from fleettwin.ships import History, LeadTable

Q = np.array([-120.0, -30.0, 5.0, 60.0, 180.0])


def tank(i=0, eta=6000.0, late=0.0, slack=20, start=1000.0, km=150, port="A"):
    drive = km / 65 * 60 + 45
    return dict(id=i, ship=i, name="S", port=port, city="C", km=km, drive=drive, eta=eta, q=Q, start=start, arrival=eta + late, real_drive=drive,
                due=eta + HANDLING + drive + slack * HOUR)


def test_futures_never_lie_in_the_past_and_collapse_on_arrival():
    t = tank(late=300)
    before, overdue = futures(t, 3000), futures(t, 6200)
    assert before.min() < t["eta"] < before.max()
    assert overdue.min() > 6200 and overdue.mean() > before.mean()
    assert futures(t, 6300).tolist() == [6300]


@pytest.mark.parametrize("planner", [Engine(), Engine(see=knows_all), Rule(None), Rule(0.0), Rule(360.0)])
@pytest.mark.parametrize("late", [-200, 0, 90, 900, 2500])
def test_every_tank_is_collected_once_after_its_ship(planner, late):
    ts = [tank(i, late=late, eta=6000 + 40 * i) for i in range(6)]
    rows = simulate(ts, planner)
    assert [r["id"] for r in rows] == list(range(6))
    for t, r in zip(ts, rows):
        assert r["pickup"] >= t["arrival"] + HANDLING
        assert r["cost"] == pytest.approx(sum(r[k] for k in ("price", "waiting", "wasted", "changes", "late")))


def test_planner_cannot_see_the_arrival_early():
    """Two ships that differ only in their hidden arrival get the same bookings until the first one is in."""
    log = []
    for late in (400, 1500):
        trace = []
        simulate([tank(late=late, slack=4, km=400)], Engine(), trace=trace)
        log.append([x for x in trace if x[0] < 6400])
    assert log[0] == log[1] and log[0]


def test_trucks_per_day_are_respected():
    trace = []
    rows = simulate([tank(i) for i in range(12)], Engine(see=knows_all), trace=trace)
    for h in HAULIERS:
        days = [int(r["pickup"] // 1440) for r in rows if r["haulier"] == h.name]
        assert all(days.count(d) <= h.trucks for d in days)


def test_late_ship_costs_waiting_then_a_wasted_trip():
    t, h = tank(slack=500), HAULIERS[1]
    ready = lambda x: np.array([6000.0 + x])
    slot, price = np.array([6000.0]), h.price(t["km"])
    cost = lambda x: slot_costs(t, h, slot, ready(x), HAULIERS)[0]
    assert cost(0) == cost(60) == price
    assert cost(180) == price + 2 * h.wait_hour
    assert cost(300) == h.wasted * price + on_arrival(t, ready(300), HAULIERS)[0]


def test_history_only_counts_arrivals_already_reported():
    a = dict(ship="x", port="p", area="q", known=100.0, error=500.0)
    ask = lambda said: History([a]).row(dict(ship="x", port="p", area="q", said=said))
    assert ask(99.0)[-1] == 0 and ask(101.0)[-1] > 0


def test_table_uses_errors_with_the_same_notice():
    calls = [dict(eta=5000.0, said=5000.0 - (120 if i < 50 else 3000)) for i in range(100)]
    y = np.array([10.0] * 50 + [90.0] * 50)
    q = LeadTable().fit(None, y, calls).predict(None, [calls[0], calls[-1]])
    assert q[0].tolist() == [10.0] * 5 and q[1].tolist() == [90.0] * 5


def test_waiting_for_a_scarce_truck_is_not_free_for_everyone():
    """The first version let every tank count on the same cheap truck and lost to a simple rule."""
    ts = [tank(i, slack=12, km=300) for i in range(5)]
    plan = Engine().plan(3000.0, ts, {}, lambda h, p, d: h.trucks)
    assert sum(b is not None and b[0].name == "Contract" for b in plan.values()) >= 2
