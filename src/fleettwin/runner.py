"""Drives a simulated day: world -> unreliable transport -> policy -> world."""
import heapq

from .config import TransportConfig
from .events import Transport

TICK = 5.0
INF = float("inf")


class Sim:
    """One world and one policy, advanced step by step. The benchmark runs it to the end;
    the live control tower advances it with the clock and injects trouble on the way."""

    def __init__(self, world, policy, shadow=None, transport=TransportConfig(), record=None):
        self.world, self.policy, self.shadow, self.record = world, policy, shadow, record
        self.pipe, self.inbox, self.n, self.tick, self.now = Transport(transport, world.seed), [], 0, 0.0, 0.0

    def emit(self, events):
        for e in events:
            for at, ev in self.pipe.send(e):
                self.n += 1
                heapq.heappush(self.inbox, (at, self.n, ev))

    def step(self, until=INF) -> bool:
        """Handle the next happening at or before `until`. False if there is none."""
        world = self.world
        t_world = world.heap[0][0] if world.heap else INF
        t_in = self.inbox[0][0] if self.inbox else INF
        if min(t_world, t_in, self.tick) > until:
            return False
        if t_world <= min(t_in, self.tick):
            self.emit(world.step())
            self.now = max(self.now, world.now)
            return True
        now, got = min(t_in, self.tick), []
        if now == self.tick:
            self.tick += TICK
        while self.inbox and self.inbox[0][0] <= now:
            got.append(heapq.heappop(self.inbox)[2])
        world.now = self.now = max(self.now, now)
        if self.record is not None:
            self.record.extend((now, e) for e in got)
        current = {k: list(q) for k, q in world.queues.items()}
        if self.shadow is not None:
            self.shadow.on_events(now, got, current)
        plan = self.policy.on_events(now, got, current)
        if plan is not None:
            self.emit(world.apply_plan(plan))
        return True

    def advance(self, until: float) -> None:
        while not self.world.done and self.step(until):
            pass
        self.now = self.world.now = max(self.now, until)

    def inject(self, events) -> None:
        self.emit(events)


def run_day(world, policy, shadow=None, transport=TransportConfig(), record=None) -> None:
    """`shadow` sees the same events but its plans are never applied.
    `record`, if given, collects (arrival_time, event) deliveries."""
    sim = Sim(world, policy, shadow, transport, record)
    while not world.done:
        sim.step()
        if sim.now > 14 * 1440:
            raise RuntimeError(f"day {world.seed} did not finish: {len(world.delivered)}/{len(world.orders)} delivered")
