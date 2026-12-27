import random

from fleettwin.eta import DriftMonitor, EtaModel, evaluate


def legs(n, factor, seed):
    r = random.Random(seed)
    out = []
    for i in range(n):
        m = r.uniform(20, 300)
        x = m * r.lognormvariate(0, 0.25) * factor
        out.append(dict(a=str(r.randrange(20)), b=str(r.randrange(20)), ftl=i % 2 == 0, start=i * 5.0, mins=m, total=1.4 * x, drive=x))
    return out


def test_monitor_repairs_a_shift_and_ignores_stability():
    base = EtaModel(legs(3000, 1.0, 1))
    calm, moved = DriftMonitor(base), DriftMonitor(base)
    for i in range(0, 1500, 100):
        calm.observe(legs(1500, 1.0, 2)[i:i + 100])
        moved.observe(legs(1500, 1.5, 2)[i:i + 100])
    assert calm.model is base
    assert moved.model is not base
    new = legs(1000, 1.5, 3)
    assert evaluate(moved.model, new)["door_to_door"]["mae"] < 0.8 * evaluate(base, new)["door_to_door"]["mae"]
