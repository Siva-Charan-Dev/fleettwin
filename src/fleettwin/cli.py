"""Command line. `fleettwin <command> --help` lists the options."""
import argparse
import json
import pickle
import random
from pathlib import Path

from . import bench

RESULTS = Path("results")


def save(name, obj):
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / name).write_text(json.dumps(obj, indent=1), encoding="utf8")
    print("wrote", RESULTS / name)


def benchmark(a):
    from .regions import REGIONS
    regions = REGIONS if a.region == "all" else [a.region]
    for region in regions:
        r, _ = bench.context(region)
        days = (r.train_days if a.train else r.test_days)[:a.days]
        jobs = [(region, d, p, s, None) for p in a.policies.split(",")[::-1] for d in days for s in range(a.seeds)]
        rows = bench.run(jobs, a.workers)
        s = bench.summarise(rows)
        s = {p: s[p] for p in a.policies.split(",")}
        print(f"\n## {region}: {len(days)} days x {a.seeds} seeds\n" + bench.table(s))
        save(f"benchmark-{region.replace('/', '-').replace(' ', '-')}{'-train' if a.train else ''}.json", s)


def booking(a):
    from .shipbench import test
    out = test(a.workers, a.seeds)
    for p, r in out["policies"].items():
        c = r["vs_rule"]
        print(f"{p:26s} cost {r['cost']:.0f}  on time {100 * r['on_time']:.1f}%  waiting+wasted+changes {r['waiting'] + r['wasted'] + r['changes']:.1f}"
              + (f"  vs rule {100 * c['value']:+.1f}% ({100 * c['low']:+.1f} to {100 * c['high']:+.1f})" if c else ""))
    for k, c in out["engine_vs_rule_when"].items():
        print(f"  {k:24s} {100 * c['value']:+.1f}% ({100 * c['low']:+.1f} to {100 * c['high']:+.1f})")
    save("booking.json", out)


def _shadow_day(d):
    from .audit import AuditLog
    from .shadow import compare
    r, know = bench.context("germany")
    path = Path(f"artifacts/shadow/day-{d}.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)                        # this command's own output from an earlier run
    log = AuditLog(str(path))
    out = compare(know, r.day(d), audit=log)
    rep = log.replay(out["decision"])
    return dict(out, replay_identical=rep["identical"], chain_intact=log.verify() is None)


def shadow(a):
    from concurrent.futures import ProcessPoolExecutor
    r, _ = bench.context("germany")
    with ProcessPoolExecutor(a.workers) as ex:
        rows = list(ex.map(_shadow_day, r.test_days))
    n = sum(x["orders"] for x in rows)
    out = dict(days=len(rows), orders=n, loaded_km=sum(x["loaded_km"] for x in rows), same_truck=sum(x["same_truck"] * x["orders"] for x in rows) / n,
               replays_identical=sum(x["replay_identical"] for x in rows), chains_intact=sum(x["chain_intact"] for x in rows),
               days_engine_fewer_empty_km=sum(x["engine"]["empty_km"] < x["human"]["empty_km"] for x in rows))
    for who in ("human", "human_km_only", "engine"):
        out[who] = {k: sum(x[who][k] for x in rows) for k in rows[0][who]}
    rng, k = random.Random(0), "empty_km"
    for who in ("human", "human_km_only"):
        def cut(sample):
            return 1 - sum(x["engine"][k] for x in sample) / sum(x[who][k] for x in sample)
        ds = sorted(cut(rng.choices(rows, k=len(rows))) for _ in range(2000))
        out[f"empty_km_cut_vs_{who}"] = dict(value=cut(rows), low=ds[50], high=ds[1950])
    print(json.dumps(out, indent=1))
    save("shadow.json", dict(summary=out, days=rows))


def drift(a):
    from . import india
    from .drift import stress
    ds = india.load()
    out = dict(no_drift=stress(ds, 1.0), stress=stress(ds, a.factor))
    save("drift.json", out)


def eta(a):
    from . import india
    from .eta import EtaModel, evaluate
    ds = india.load()
    out = evaluate(EtaModel(ds.train), ds.test)
    print(json.dumps(out, indent=1))
    save("eta.json", out)


def _episode(job):
    from .config import CostWeights, EngineConfig
    from .engine import Engine
    from .rl import Recorder
    from .runner import run_day
    from .world import World
    region, day, seed, scenarios = job
    r, know = bench.context(region)
    w = World(r.day(day), 100 + seed)
    rec = Recorder(f"{day}-{seed}", lambda: w.kpis(CostWeights())["cost"])
    run_day(w, Engine(know, EngineConfig(scenarios=scenarios), seed=day * 10 + seed, controller=rec))
    return rec.transitions(w.kpis(CostWeights())["cost"])


def rl_train(a):
    from concurrent.futures import ProcessPoolExecutor
    from .rl import fit
    r, _ = bench.context(a.region)
    jobs = [(a.region, d, s, 30) for s in range(a.seeds) for d in r.train_days]
    with ProcessPoolExecutor(a.workers) as ex:
        data = [t for ep in ex.map(_episode, jobs) for t in ep]
    print(len(jobs), "episodes,", len(data), "decisions")
    Path("artifacts/rl.pkl").write_bytes(pickle.dumps(fit(data)))


def rl_eval(a):
    from .rl import FEES
    ctl = pickle.loads(Path("artifacts/rl.pkl").read_bytes())         # written by rl-train above
    r, _ = bench.context(a.region)
    rows = bench.run([(a.region, d, p, s, ctl if p == "rl" else None) for p in ("rl", "twin", "solver", "insertion", "greedy")
                      for d in r.test_days for s in range(a.seeds)], a.workers)
    s = bench.summarise(rows, base="solver")
    for p in s:
        mine = [x for x in rows if x["policy"] == p]
        acts: dict = {}
        for x in mine:
            for k, v in x["actions"].items():
                acts[k] = acts.get(k, 0) + v
        s[p].update(actions=acts, fees=sum(FEES[k] * v for k, v in acts.items()) / sum(x["orders"] for x in mine))
        s[p]["cost_with_fees_per_order"] = s[p]["cost_per_order"] + s[p]["fees"]
    print(bench.table(s))
    print({p: (round(v["cost_with_fees_per_order"], 1), v["actions"]) for p, v in s.items()})
    save("rl.json", s)


def replay(a):
    from .audit import AuditLog
    log = AuditLog(a.db)
    bad = log.verify()
    print("hash chain:", "intact" if bad is None else f"broken at record {bad}")
    print(json.dumps(log.replay(a.id), indent=1))


def serve(a):
    import uvicorn
    from . import service
    uvicorn.run(service.worker_app() if a.command == "worker" else service.engine_from_env(), host=a.host, port=a.port, log_level="warning")


def _tower(a, executor=None):
    from .live import Tower
    if a.region == "sample":                                    # works without any download
        from .sample import region
        know, day = region(a.day, orders=60, trucks=14)
    else:
        r, know = bench.context(a.region)
        day = r.day(a.day)
    return Tower(day, know, executor=executor)


def live(a):
    import uvicorn
    from .executor import PoolExecutor
    from .live import LiveServer, live_app
    pool = PoolExecutor(a.workers)
    print("preparing the day ...", flush=True)
    server = LiveServer(lambda: _tower(a, pool))
    print(f"control tower: http://{a.host}:{a.port}", flush=True)
    try:
        uvicorn.run(live_app(server), host=a.host, port=a.port, log_level="warning")
    finally:
        server.close()
        pool.close()


def record(a):
    """Static demo: the same page plus one recorded day, for any web host."""
    import shutil
    from .live import WEB, record as run

    def trouble(t):
        k = next((x["id"] for x in t.sim.world.trucks if x["status"] == "loaded"), None)
        if k is not None:
            t.break_down(k, 180)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rec = run(_tower(a), [(600, trouble), (690, lambda t: t.add_order((53.55, 9.99), (48.14, 11.58), 14)), (780, trouble)], until=6 * 1440)
    if (a.region, a.day) == ("germany", 97):
        rec["why"] = "Of the 35 test days, this one has the result closest to the median. The breakdowns and one order were added for the demo."
    (out / "replay.json").write_text(json.dumps(rec, separators=(",", ":")), encoding="utf8")
    shutil.copy(WEB / "index.html", out / "index.html")
    print("wrote", out, len(rec["frames"]), "frames")


def forecast(a):
    """Everything the live page needs. It is trained only on arrivals reported before `until`, so
    every later arrival that the page looks up is a fair test."""
    import numpy as np
    from . import booking as b, ships
    cut = ships.minutes(a.until + "T00:00:00Z")
    calls = [c for c in ships.load()[0] if c["known"] < cut and c["kind"] == "container"]      # ferries on fixed schedules would make it look too good
    table = ships.LeadTable().fit(None, np.array([c["error"] for c in calls]), calls).table
    out = dict(trained_until=a.until, calls=len(calls), quantiles=ships.QS, notice_hours=ships.LEADS, errors=[[round(float(x), 1) for x in table[k]] for k in sorted(table)],
               ports={f"{k[0]}/{k[1]}": v for k, v in b.PORTS.items()}, cities=b.CITIES, hauliers=[vars(h) for h in b.HAULIERS],
               handling=b.HANDLING, late_hour=b.LATE_HOUR, late_once=b.LATE_ONCE, drive=b.DRIVE.tolist(), plenty=b.PLENTY)
    Path(a.out, "forecast.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf8")
    print("wrote", Path(a.out, "forecast.json"), len(calls), "arrivals")


def main(argv=None):
    p = argparse.ArgumentParser(prog="fleettwin")
    sub = p.add_subparsers(dest="command", required=True)

    def cmd(name, fn, help_, **opts):
        c = sub.add_parser(name, help=help_)
        c.set_defaults(fn=fn)
        for k, v in opts.items():
            c.add_argument("--" + k, **(dict(action="store_true") if v is False else dict(default=v, type=int if v is None else type(v))))

    cmd("booking", booking, "haulier booking on the real ship arrivals of 2026", seeds=3, workers=8)
    cmd("benchmark", benchmark, "closed-loop comparison on unseen days", region="germany", days=None, seeds=1,
        policies="greedy,insertion,solver,hedged,twin", workers=8, train=False)
    cmd("shadow", shadow, "engine against the real dispatchers' plans", workers=8)
    cmd("eta", eta, "travel-time accuracy on unseen real trips")
    cmd("drift", drift, "retraining stress test", factor=1.35)
    cmd("rl-train", rl_train, "train the replanning policy", region="germany", seeds=2, workers=8)
    cmd("rl-eval", rl_eval, "compare the replanning policy on unseen days", region="germany", seeds=1, workers=8)
    cmd("replay", replay, "recompute a recorded decision", db="artifacts/audit.db", id=1)
    cmd("worker", serve, "stateless twin worker", host="127.0.0.1", port=8001)
    cmd("engine", serve, "engine API in shadow mode", host="127.0.0.1", port=8000)
    cmd("live", live, "control tower: watch a day, break trucks, add orders", region="germany", day=100, workers=4, host="127.0.0.1", port=8080)
    cmd("record", record, "write the static demo page", region="germany", day=97, out="site/trucks")
    cmd("forecast", forecast, "write the arrival forecast table used by the live page", until="2026-12-01", out="site")
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
