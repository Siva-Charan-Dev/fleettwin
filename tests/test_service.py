import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient

from fleettwin.audit import AuditLog
from fleettwin.config import EngineConfig
from fleettwin.engine import Engine
from fleettwin.executor import HttpExecutor, InlineExecutor, PoolExecutor, WorkerError
from fleettwin.policies import GreedyPolicy
from fleettwin.runner import run_day
from fleettwin.sample import region, snapshot
from fleettwin.service import engine_app, worker_app
from fleettwin.world import World

ROOT = Path(__file__).parents[1]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def worker():
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(worker_app(), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(5)


def test_all_executors_agree(worker):
    snap = snapshot(1)
    plans = [{0: [o["id"] for o in snap["orders"]]}, {1: [0, 1, 2]}]
    want = InlineExecutor().run(snap, plans, 3, 30)
    pool = PoolExecutor(2)
    try:
        assert pool.run(snap, plans, 3, 30) == want
    finally:
        pool.close()
    assert HttpExecutor([worker], shard_size=7).run(snap, plans, 3, 30) == want


def test_dead_worker_is_retried_elsewhere(worker):
    snap = snapshot(1)
    ex = HttpExecutor([f"http://127.0.0.1:{free_port()}", worker], shard_size=5)
    assert ex.run(snap, [{}], 3, 20) == InlineExecutor().run(snap, [{}], 3, 20)
    assert ex.retried > 0


def test_all_workers_dead_is_an_error_not_a_guess():
    with pytest.raises(WorkerError):
        HttpExecutor([f"http://127.0.0.1:{free_port()}"], retries=1).run(snapshot(1), [{}], 3, 5)


def test_engine_api_recommends_and_replays():
    know, day = region(3)
    api = TestClient(engine_app(Engine(know, EngineConfig(scenarios=10, polish_rounds=10), shadow=True, audit=AuditLog())))
    rec, advised = [], None
    run_day(World(day), GreedyPolicy(day.net), record=rec)
    for now in sorted({t for t, _ in rec})[:40]:
        r = api.post("/events", json=dict(now=now, events=[e.to_dict() for t, e in rec if t == now], plan={})).json()
        advised = r if r["recommendation"] is not None else advised
    assert advised and api.post(f"/decisions/{advised['decision']}/replay").json()["identical"]
    assert api.get("/audit/verify").json()["intact"]
    assert "snapshot" not in api.get("/decisions/1").json() and api.get("/decisions/999").status_code == 404
    assert len(api.get("/state", params={"now": 100}).json()["trucks"]) == day.trucks


def test_manifests_are_consistent():
    docs = [d for f in ("worker", "engine") for d in yaml.safe_load_all((ROOT / f"k8s/{f}.yaml").read_text())]
    dep = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}
    for svc in (d for d in docs if d["kind"] == "Service"):
        pod = dep[svc["metadata"]["name"]]["spec"]["template"]
        assert svc["spec"]["selector"].items() <= pod["metadata"]["labels"].items()
        assert svc["spec"]["ports"][0]["targetPort"] == pod["spec"]["containers"][0]["ports"][0]["containerPort"]
    env = {e["name"]: e["value"] for e in dep["engine"]["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["TWIN_WORKERS"] == "http://twin-worker" and dep["engine"]["spec"]["replicas"] == 1
