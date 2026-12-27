"""Live control tower: one real day, played at any speed, with the engine deciding as it goes.

Two identical worlds run side by side. The engine plans one, nearest-truck dispatch the other,
and every injected breakdown or order hits both. A single thread owns the simulation; the web
layer only reads finished frames and queues commands, so a slow replan never blocks a page.
"""
import json
import queue
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from .config import CostWeights, EngineConfig
from .engine import Engine
from .policies import GreedyPolicy
from .runner import Sim
from .world import World

WEB = Path(__file__).parent / "web"
START, MAX_ORDERS = 360.0, 60             # opens at 06:00; at most this many orders added by hand
STATUS = {"idle": 0, "empty": 1, "waiting": 2, "loaded": 3, "repair": 4}
PLANS = {"keep": "kept the current plan", "hedged": "hedged plan", "solver_p50": "plan for typical travel times",
         "solver_p75": "cautious plan", "solver_p90": "very cautious plan"}
TRIGGERS = {"order_created": "new order", "inspection_failed": "failed check", "truck_repaired": "truck repaired",
            "delay_reported": "delay", "truck_available": "truck available"}


def source(region: str) -> str:
    if region.startswith("germany"):
        return "Real German orders (Zenodo 19052657, Apache 2.0) with simulated driving."
    return "Real Indian orders with simulated driving." if region.startswith("india") else "Invented sample orders, simulated driving."


def clock(t: float) -> str:
    return f"{'+' + str(int(t // 1440)) + 'd ' if t >= 1440 else ''}{int(t % 1440) // 60:02d}:{int(t % 60):02d}"


class Tower:
    def __init__(self, day, know, cfg=EngineConfig(), executor=None, journal=None, start=START):
        self.day, self.greedy = day, Sim(World(day), GreedyPolicy(day.net))
        self.engine = Engine(know, cfg, executor=executor, journal=journal, seed=day.day)
        self.sim = Sim(World(day), self.engine)
        self.orders, self.log, self.seen, self.added = [], [], 0, 0
        self.stopped: dict[int, float] = {}            # truck -> until, for breakdowns on the road
        for o in day.orders:
            self._list(o)
        self.t = start
        self._advance()

    def _list(self, o):
        self.orders.append([o["p"][0], o["p"][1], o["d"][0], o["d"][1], round(o["ready"]), round(o["due"])])

    def _advance(self):
        for s in (self.sim, self.greedy):
            s.advance(self.t)
        for d in self.engine.decisions[self.seen:]:
            why = sorted({TRIGGERS.get(x, x) for x in d["triggers"]}) or ["hourly check"]
            self.say(d["now"], "plan", f"Replanned {d['open']} orders in {d['latency']:.1f} s ({', '.join(why)}): {PLANS.get(d['chosen'], d['chosen'])}")
        self.seen = len(self.engine.decisions)

    def advance(self, minutes: float):
        self.t += minutes
        self._advance()

    def say(self, t, kind, text):
        self.log.append([len(self.log), clock(t), kind, text])

    def break_down(self, truck: int, minutes: float):
        if not 0 <= truck < len(self.sim.world.trucks) or not 5 <= minutes <= 1440:
            raise ValueError("unknown truck or unreasonable duration")
        moving = self.sim.world.trucks[truck]["status"] in ("empty", "loaded")
        self.sim.inject(self.sim.world.break_down(truck, minutes))
        if moving:
            self.stopped[truck] = self.t + minutes
        try:
            self.greedy.inject(self.greedy.world.break_down(truck, minutes))
        except ValueError:
            pass                                       # there it happens to be standing already
        self.say(self.t, "trouble", f"Truck {truck + 1} broke down for {minutes:.0f} min")

    def add_order(self, p, d, hours: float = 8.0):
        if self.added >= MAX_ORDERS:
            raise ValueError("enough orders added for one day")
        (a, b), (c, e) = p, d
        if not all(-90 <= x <= 90 for x in (a, c)) or not all(-180 <= x <= 180 for x in (b, e)) or not 1 <= hours <= 72:
            raise ValueError("not a place on the map, or an unreasonable deadline")
        n = self.added = self.added + 1
        for s in (self.sim, self.greedy):
            i = s.world.add_order([a, b, f"live-{n}a"], [c, e, f"live-{n}b"], self.t + 30, self.t + 60 * hours)
        self._list(self.sim.world.orders[i])
        self.say(self.t, "order", f"New order {i + 1}, due {clock(self.t + 60 * hours)}")
        return i

    def frame(self) -> dict:
        """Everything the page shows, as compact JSON."""
        w, trucks = self.sim.world, []
        for tr in w.trucks:
            moving = tr["status"] in ("empty", "loaded")
            pos = w._pos(tr) if moving else tr["loc"]
            halted = self.stopped.get(tr["id"], 0) > self.t and moving
            trucks.append([round(pos[0], 4), round(pos[1], 4), (5 if tr["status"] == "empty" else 6) if halted else STATUS[tr["status"]],
                           -1 if tr["order"] is None else tr["order"], w.queues[tr["id"]]])
        k = []
        for s in (self.sim, self.greedy):
            x = s.world.kpis(CostWeights())
            k.append([round(x["empty_km"]), x["orders"], x["late_orders"], round(x["cost"])])
        d = self.engine.decisions[-1] if self.engine.decisions else None
        st = self.engine.state.stats
        return dict(t=round(self.t, 2), trucks=trucks, orders="".join({"future": "f", "open": "o", "active": "a", "done": "d"}[w.state[i]] for i in sorted(w.state)),
                    kpi=k, decision=d and dict(t=round(d["now"]), chosen=d["chosen"], latency=round(d["latency"], 2), n=len(self.engine.decisions),
                                               scores={n: v and round(v) for n, v in d["scores"].items()}),
                    stream=[st["accepted"], st["duplicate"], st["out_of_order"], st["too_late"]], log=self.log[-40:], done=w.done and self.greedy.world.done)

    def meta(self) -> dict:
        return dict(region=self.day.region, source=source(self.day.region), day=self.day.day, trucks=len(self.sim.world.trucks), orders=self.orders)


class LiveServer:
    def __init__(self, make_tower, speed=120.0):
        self.make, self.speed, self.playing = make_tower, speed, True
        self.commands: queue.Queue = queue.Queue(maxsize=50)
        self.tower = make_tower()
        self.version, self.busy = 0, False
        self._publish()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _publish(self):
        self.version += 1
        self.latest = json.dumps(dict(self.tower.frame(), v=self.version, speed=self.speed, playing=self.playing, added=self.tower.orders[len(self.tower.day.orders):]))

    def _loop(self):
        last = time.monotonic()
        while not self._stop.is_set():
            changed = False
            while not self.commands.empty():
                fn, fut = self.commands.get()
                try:
                    fut.set_result(fn())
                except Exception as e:                 # the caller gets the reason, the loop survives
                    fut.set_exception(e)
                changed = True
            now = time.monotonic()
            dt, last = min(now - last, 0.25), now      # the clock waits while the engine thinks
            if self.playing and not (self.tower.sim.world.done and self.tower.greedy.world.done):
                self.busy = True
                self.tower.advance(dt * self.speed / 60)
                self.busy, changed = False, True
            if changed:
                self._publish()
            time.sleep(0.1)

    def call(self, fn):
        fut: Future = Future()
        self.commands.put(((fn), fut), timeout=2)
        return fut.result(timeout=30)

    def control(self, playing=None, speed=None, restart=False):
        def do():
            if restart:
                self.tower = self.make()
            if playing is not None:
                self.playing = playing
            if speed is not None:
                if not 1 <= speed <= 1200:
                    raise ValueError("speed must be between 1 and 1200")
                self.speed = speed
        self.call(do)

    def close(self):
        self._stop.set()
        self.thread.join(5)


def live_app(server: LiveServer):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import FileResponse, StreamingResponse
    from pydantic import BaseModel

    app = FastAPI(title="fleettwin control tower")

    class Control(BaseModel):
        playing: bool | None = None
        speed: float | None = None
        restart: bool = False

    class Breakdown(BaseModel):
        truck: int
        minutes: float = 120

    class Order(BaseModel):
        pickup: tuple[float, float]
        drop: tuple[float, float]
        hours: float = 8

    def run(fn):
        try:
            return fn()
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/")
    def page():
        return FileResponse(WEB / "index.html")

    @app.get("/api/meta")
    def meta():
        return server.tower.meta()

    @app.get("/api/stream")
    def stream():
        def gen():
            sent = -1
            while True:
                if server.version != sent:
                    sent = server.version
                    yield f"data: {server.latest}\n\n"
                time.sleep(0.15)
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/api/frame")
    def frame():
        return json.loads(server.latest)

    @app.post("/api/control")
    def control(c: Control):
        run(lambda: server.control(c.playing, c.speed, c.restart))
        return {"ok": True}

    @app.post("/api/breakdown")
    def breakdown(b: Breakdown):
        run(lambda: server.call(lambda: server.tower.break_down(b.truck, b.minutes)))
        return {"ok": True}

    @app.post("/api/orders")
    def orders(o: Order):
        return {"order": run(lambda: server.call(lambda: server.tower.add_order(o.pickup, o.drop, o.hours)))}

    return app


def record(tower: Tower, script: list[tuple], until: float, step=3.0) -> dict:
    """Plays a day with scripted trouble and keeps every frame, for a page without a server.
    `script` holds (time, function of the tower), in time order."""
    meta, frames, script = tower.meta(), [], list(script)
    sent = 0
    while tower.t < until and not (frames and frames[-1]["done"]):
        while script and script[0][0] <= tower.t:
            script.pop(0)[1](tower)
        f = tower.frame()
        f["log"], sent = tower.log[sent:], len(tower.log)
        frames.append(f)
        tower.advance(step)
    return dict(meta, orders=tower.orders, step=step, frames=frames)
