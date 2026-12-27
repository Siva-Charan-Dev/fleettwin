"""HTTP surface. The same image runs as a stateless twin worker or as the engine API."""
import os
import threading

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from .events import Event
from .twin import simulate


def worker_app() -> FastAPI:
    app = FastAPI(title="twin-worker")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/simulate")
    def run(body: dict):        # sync on purpose: runs in the thread pool, keeps /healthz responsive
        return {"results": simulate(body["snap"], body["plans"], body["seed"], body["lo"], body["hi"]), "pod": os.getenv("HOSTNAME", "local")}

    return app


class Batch(BaseModel):
    now: float
    events: list[dict]
    plan: dict[int, list[int]] = {}


def engine_app(engine) -> FastAPI:
    """Shadow by default: it returns recommendations and never executes anything."""
    app, lock = FastAPI(title="fleettwin-engine"), threading.Lock()

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/events")
    def events(b: Batch):
        with lock:
            plan = engine.on_events(b.now, [Event.from_dict(e) for e in b.events], b.plan)
            return {"recommendation": plan, "decision": len(engine.audit) if plan is not None else None,
                    "stream": engine.state.stats}

    @app.get("/state")
    def state(now: float):
        with lock:
            return {"trucks": engine.state.truck_views(now), "open_orders": engine.state.open_orders(),
                    "digest": engine.state.digest(), "recovered_events": engine.recovered}

    @app.get("/decisions/{i}")
    def decision(i: int):
        try:
            rec = engine.audit.get(i)
        except KeyError:
            raise HTTPException(404, "no such decision")
        return {k: v for k, v in rec.items() if k != "snapshot"}

    @app.post("/decisions/{i}/replay")
    def replay(i: int):
        try:
            return engine.audit.replay(i)
        except KeyError:
            raise HTTPException(404, "no such decision")

    @app.get("/audit/verify")
    def verify():
        bad = engine.audit.verify()
        return {"intact": bad is None, "first_bad_record": bad, "records": len(engine.audit)}

    return app


def engine_from_env() -> FastAPI:
    from .audit import AuditLog
    from .engine import Engine
    from .executor import HttpExecutor, InlineExecutor
    from .journal import Journal
    from .regions import load_knowledge
    urls = [u for u in os.getenv("TWIN_WORKERS", "").split(",") if u]
    return engine_app(Engine(load_knowledge(os.getenv("REGION", "germany")), shadow=True,
                             executor=HttpExecutor(urls) if urls else InlineExecutor(),
                             audit=AuditLog(os.getenv("AUDIT_DB", "artifacts/audit.db")),
                             journal=Journal(os.getenv("JOURNAL_DB", "artifacts/journal.db"))))
