"""Drift: does champion / challenger retraining help when travel times shift?

The recorded weeks contain no real shift, so this is a labelled stress test: real trips in
their real order, with every duration from a chosen day onwards multiplied by a factor."""
from .eta import DriftMonitor, EtaModel, evaluate


def stress(ds, factor=1.35, from_day=17, first=15, last=21) -> dict:
    model = EtaModel(ds.train)
    mon, days = DriftMonitor(model), []
    for d in range(first, last + 1):
        k = factor if d >= from_day else 1.0
        legs = [dict(g, total=g["total"] * k, drive=g["drive"] * k) for g in ds.test if d * 1440 <= g["start"] < (d + 1) * 1440]
        if not legs:
            continue
        a, b = (evaluate(m, legs)["door_to_door"] for m in (model, mon.model))      # scored before learning from the day
        days.append(dict(day=d, factor=k, n=len(legs), frozen={x: a[x] for x in ("mae", "pinball", "cover90")},
                         monitored={x: b[x] for x in ("mae", "pinball", "cover90")}))
        for i in range(0, len(legs), 100):
            mon.observe(legs[i:i + 100], tag=d)
    return dict(factor=factor, from_day=from_day, days=days, retrains=mon.log)
