"""The live run, played on made-up ships: a feed folder is written hour by hour, as the recorder does."""
import json
import math
import random

import numpy as np
import pytest

from fleettwin.booking import HANDLING, HAULIERS, HOUR, Engine, Rule, simulate, tanks
from fleettwin.ships import minutes
from fleettwin.track import FORECAST, LiveRule, Track, errors, iso, table

T0 = minutes("2026-11-10T00:00:00Z")
AT_SEA, BERTH = (59.6, 22.0), (60.2137, 25.1902)


def ship(i, eta, arrival, changes=(), reported=0.0, tracked=True):
    """`changes`: (time, new ETA). `reported`: delay until the port reports the arrival. `tracked`: has a position signal."""
    return dict(id=str(i), eta=[(T0 - 6000, eta), *changes], arrival=arrival, reported=reported, tracked=tracked)


def fleet(n=14, seed=1, **kw):
    r = random.Random(seed)
    etas = [T0 + 3000 + r.uniform(0, 9000) for _ in range(n)]
    return [ship(900 + i, round(e), round(e + r.choice((-90, 0, 30, 200, 700, 1500)) + r.uniform(0, 50)), **kw) for i, e in enumerate(etas)]


def feed(folder, ships, now, positions=True):
    """What the recorder would have saved by `now`."""
    (folder / "positions").mkdir(parents=True, exist_ok=True)
    stamp = lambda m: iso(m).replace("Z", ":00Z")
    calls = "".join(f"{s['id']},50,Ship {s['id']},{s['id']},SEXXX\n" for s in ships)
    (folder / "calls.csv").write_text("portCallId,vesselTypeCode,vesselName,imoLloyds,prevPort\n" + calls)
    rows, where = [], []
    for s in ships:
        base, known = f"{s['id']},Ship {s['id']},{s['id']},FIHEL,VUOS", [(said, eta) for said, eta in s["eta"] if said <= now]
        rows += [f"{base},{stamp(eta)},{stamp(said)}," for said, eta in known]
        if s["arrival"] + s["reported"] <= now:
            rows.append(f"{base},{stamp(known[-1][1])},{stamp(known[-1][0])},{stamp(s['arrival'])}")
        if positions and s["tracked"]:
            for t in np.arange(T0, now + 1, HOUR):
                lat, lon = BERTH if t >= s["arrival"] else AT_SEA
                where.append((t, f"{stamp(t)},{s['id']},{s['id']},{lat},{lon},{0.0 if t >= s['arrival'] else 14.0},90,0"))
    (folder / "eta-revisions.csv").write_text("portCallId,vesselName,imoLloyds,portToVisit,portAreaCode,eta,etaTimestamp,ata\n" + "\n".join(rows) + "\n")
    (folder / "positions" / "2026-11.csv").write_text("time,mmsi,portCallId,lat,lon,speed_knots,course,nav_status\n" + "\n".join(x for _, x in sorted(where)) + "\n")


def play(folder, ships, hours=320, skip=(), **kw):
    """Every run starts from the files alone, like a new machine on GitHub."""
    for h in range(hours):
        if h not in skip:
            feed(folder, ships, T0 + h * HOUR, **kw)
            Track(folder).run(T0 + h * HOUR)
    return {n: table(folder / "track" / f"{n}.csv") for n in ("tanks", "decisions", "results")}, json.loads((folder / "track" / "scoreboard.json").read_text(encoding="utf8"))


def test_replay_gives_exactly_the_backtest(tmp_path):
    ships = fleet()
    out, board = play(tmp_path, ships)
    f = json.loads(FORECAST.read_text(encoding="utf8"))
    calls = [dict(id=s["id"], name="", port="FIHEL", area="VUOS", eta=s["eta"][0][1], said=T0 - 6000, ata=s["arrival"]) for s in ships]
    for name, planner in (("engine", Engine()), ("rule", Rule(6 * HOUR))):
        t = tanks(calls, [errors(f, c["eta"], c["said"]) for c in calls])
        want = {(str(x["ship"]), x["city"], round(r["cost"], 2), r["haulier"], iso(r["pickup"])) for x, r in zip(t, simulate(t, planner))}
        got = {(r["tank"].split("-")[0], r["city"], float(r["cost"]), r["haulier"], r["pickup"]) for r in out["results"] if r["planner"] == name}
        assert got == want
    assert board["tanks"] == len(out["tanks"]) == len(t) and board["missed_hours"] == 0 and board["open"] == []


def test_missed_hours_are_counted_and_never_filled_in(tmp_path):
    skip = {h for h in range(1, 320) if random.Random(h).random() < 0.5} | set(range(100, 120))
    out, board = play(tmp_path, fleet(), skip=skip)
    assert board["missed_hours"] == len([h for h in skip if h < 319 - next(k for k in range(320) if 319 - k not in skip) + 1])
    assert board["tanks"] == len(out["tanks"]) and board["open"] == []
    ran = {iso(T0 + h * HOUR) for h in range(320)} - {iso(T0 + h * HOUR) for h in skip}
    assert {d["decided_at"] for d in out["decisions"]} <= ran
    for r in out["results"]:
        assert minutes(r["pickup"]) >= minutes(r["arrival"]) + HANDLING


def test_no_hindsight(tmp_path):
    """Two worlds that differ only in when the ship really comes in: the same decisions until the first one has."""
    logs = []
    for late in (500, 1900):
        out, _ = play(tmp_path / str(late), [ship(1, T0 + 4000, T0 + 4000 + late)], hours=130)
        logs.append([d for d in out["decisions"] if minutes(d["decided_at"]) < T0 + 4500])
    assert logs[0] == logs[1] != []


def test_a_truck_is_not_written_off_without_proof_that_the_ship_was_late(tmp_path):
    """The port reports 20 hours late and the ship sends no position. The truck was in time, and is billed as in time."""
    prompt, _ = play(tmp_path / "a", [ship(1, T0 + 4000, T0 + 4010)], hours=130)
    slow, _ = play(tmp_path / "b", [ship(1, T0 + 4000, T0 + 4010, reported=1200, tracked=False)], hours=130)
    pick = lambda o: sorted((r["tank"], r["cost"]) for r in o["results"] if r["planner"] == "rule")
    assert pick(prompt) == pick(slow) != []
    booked = {(d["planner"], d["tank"]): d["to_time"] for d in slow["decisions"]}
    assert all(float(r["wasted"]) == 0 and r["pickup"] == booked[r["planner"], r["tank"]] for r in slow["results"])


def test_position_proves_an_arrival_before_the_port_reports_it(tmp_path):
    out, board = play(tmp_path, [ship(1, T0 + 4000, T0 + 4010, reported=2000)], hours=100)
    assert {r["arrival_from"] for r in out["results"]} == {"position"} and board["by_position"] == board["tanks"] > 0
    assert all(0 <= minutes(r["arrival"]) - (T0 + 4010) <= HOUR for r in out["results"])


def test_an_earlier_visit_is_not_an_arrival():
    c = dict(ship="7", port="FIHEL", area="VUOS", eta=T0 + 5000)
    assert Track.located(c, {"7": [(T0, *BERTH, 0.0), (T0 + 600, *AT_SEA, 12.0)]}) == (math.inf, T0 + 600)
    assert Track.located(c, {"7": [(T0 + 600, *AT_SEA, 12.0), (T0 + 4990, *BERTH, 0.1)]}) == (T0 + 4990, T0 + 600)


def test_a_cancelled_call_counts_for_nobody(tmp_path):
    out, board = play(tmp_path, [ship(1, T0 + 3000, math.inf), ship(2, T0 + 3000, T0 + 3010)], hours=140)
    assert board["cancelled"] == sum(t["call"] == "1" for t in out["tanks"]) > 0
    assert {r["tank"].split("-")[0] for r in out["results"]} == {"2"} and board["open"] == []


def test_the_rule_follows_an_announced_time_that_moves():
    t = dict(id="a", km=150, port="A", eta=T0 + 5000, arrival=math.inf, q=np.zeros(5), drive=180, due=T0 + 9000)
    rule, now = LiveRule(6 * HOUR), T0 + 1000
    first = min(rule.options(t, now, None).values(), key=lambda x: x[0])[1]
    same = min(rule.options(dict(t, eta=t["eta"] + 60), now, first).values(), key=lambda x: x[0])[1]
    moved = min(rule.options(dict(t, eta=t["eta"] + 600), now, first).values(), key=lambda x: x[0])[1]
    assert first[0] == HAULIERS[0] and same == first and moved[1] == first[1] + 600


def test_no_verdict_before_there_is_enough_evidence(tmp_path):
    _, board = play(tmp_path, fleet(6), hours=250)
    assert board["tanks"] > 0 and board["change"] is None
    lines = (tmp_path / "track" / "results.csv").read_text(encoding="utf8").splitlines()
    head, e, r = lines[0], *(next(x for x in lines[1:] if f",{p}," in x) for p in ("engine", "rule"))
    first = lines[0].split(",").index("first_announced")
    many = []
    for i in range(120):
        for row in (e, r):
            c = row.split(",")
            c[first] = iso(T0 + i * 500)
            many.append(",".join(c))
    (tmp_path / "track" / "results.csv").write_text("\n".join([head, *many]) + "\n", encoding="utf8")
    change = Track(tmp_path).scoreboard()["change"]
    assert change["low"] <= change["value"] <= change["high"]
