import random

from hypothesis import given, settings, strategies as st

from fleettwin.events import Transport
from fleettwin.policies import GreedyPolicy
from fleettwin.runner import run_day
from fleettwin.sample import region
from fleettwin.state import ALLOWED_LATENESS, FleetState
from fleettwin.world import World


def stream(seed=0):
    _, day = region(seed)
    rec = []
    run_day(World(day), GreedyPolicy(day.net), record=rec)
    return [e for _, e in rec]


EVENTS = stream()


@settings(max_examples=60, deadline=None)
@given(st.randoms(use_true_random=False), st.integers(0, 200))
def test_any_order_and_duplicates_converge(rng, dups):
    # Within the lateness window, order and repetition must not matter.
    evs = [e for e in EVENTS if e.time <= ALLOWED_LATENESS]
    a, b = FleetState(), FleetState()
    for e in sorted(evs, key=lambda e: (e.time, e.id)):
        a.apply(e)
    mixed = evs + [rng.choice(evs) for _ in range(dups)]
    rng.shuffle(mixed)
    for e in mixed:
        b.apply(e)
    assert a.digest() == b.digest()
    assert a.truck_views(400.0) == b.truck_views(400.0)


def test_very_late_events_are_counted_and_dropped():
    s, last = FleetState(), max(EVENTS, key=lambda e: e.time)
    s.apply(last)
    first = min(EVENTS, key=lambda e: e.time)
    assert last.time - first.time > ALLOWED_LATENESS
    assert not s.apply(first) and s.stats["too_late"] == 1


def test_transport_really_misbehaves():
    from fleettwin.config import TransportConfig
    t = Transport(TransportConfig(), 1)
    sent = [d for e in EVENTS for d in t.send(e)]
    arrived = [e for _, e in sorted(sent, key=lambda x: x[0])]
    assert len(sent) > len(EVENTS)
    assert any(b.time < a.time for a, b in zip(arrived, arrived[1:]))
