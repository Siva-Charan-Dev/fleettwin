"""Events and a deliberately unreliable at-least-once transport."""
import random
from dataclasses import asdict, dataclass, field

from .config import TransportConfig


@dataclass(frozen=True)
class Event:
    id: str
    type: str
    time: float               # event time (when it happened), not arrival time
    seq: int                  # increases per source; breaks ties in event time
    truck: int | None = None
    order: int | None = None
    data: dict = field(default_factory=dict)

    @property
    def version(self) -> tuple:
        return (self.time, self.seq)

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Event":
        return Event(**d)


class Transport:
    """Turns one emitted event into one or more (arrival_time, event) deliveries."""

    def __init__(self, cfg: TransportConfig, seed):
        self.cfg, self.rng = cfg, random.Random(f"transport-{seed}")

    def send(self, ev: Event) -> list[tuple[float, Event]]:
        c, r = self.cfg, self.rng

        def lag():
            return r.uniform(1, c.slow_max) if r.random() < c.slow_prob else r.expovariate(1 / c.mean_delay)

        out = [(ev.time + lag(), ev)]
        if r.random() < c.dup_prob:
            out.append((ev.time + lag(), ev))
        return out
