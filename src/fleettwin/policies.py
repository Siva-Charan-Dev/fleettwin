"""Baselines that use the same event stream as the engine."""
from .geo import km
from .rules import allowed
from .state import FleetState


class GreedyPolicy:
    """Nearest-truck dispatch: repeatedly match the closest (idle truck, due-soon order).

    `every` > 0 makes it act only on that cadence, which is the stand-in for a human
    planner in shadow mode.
    """

    def __init__(self, net, every: float = 0.0, horizon: float = 30.0):
        self.net = net
        self.state, self.every, self.horizon, self.last = FleetState(net["typical"]), every, horizon, -1e9

    def on_events(self, now, events, plan):
        for e in events:
            self.state.apply(e)
        if now - self.last < self.every:
            return None
        plan = {k: list(q) for k, q in plan.items()}
        taken = {i for q in plan.values() for i in q}
        todo = [o for o in self.state.open_orders() if o["id"] not in taken and o["ready"] - now <= self.horizon]
        idle = {v["id"]: v for v in self.state.truck_views(now) if v["stage"] == "idle" and not plan.get(v["id"])}
        if not todo or not idle:
            return None
        self.last = now
        pairs = sorted((km(self.net, v["loc"], o["p"]), k, o["id"]) for k, v in idle.items() for o in todo if allowed(v, o))
        used = set()
        for _, k, i in pairs:
            if k not in used and i not in taken:
                used.add(k)
                taken.add(i)
                plan[k] = [i]
        return plan
