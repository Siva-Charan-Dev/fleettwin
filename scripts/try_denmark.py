"""Does the arrival model trained in Finland work around Denmark?

    python scripts/try_denmark.py        # after fetch_denmark.py

Set before the first run:
- Arrival: a cargo ship or tanker that was sailing (over 3 kn) more than 10 km from the port, or came from there, and then
  lies still (under 0.5 kn) within 6 km for an hour without reporting "At anchor". The first still minute counts.
- One row per arrival: the last ETA first heard before the arrival, for that port, not yet past when heard, less than
  48 h off. The same rules as the Finnish benchmark.
- Train on arrivals before 6 October 2025, test on ETAs heard from 6 to 26 October. No Finnish call after 1 September is used.
- Main comparison: the ETA as announced, the Finnish model unchanged, the same model trained on Danish arrivals only.
  Also shown: the Finnish model shifted to fit the Danish training arrivals, and a plain Danish table by notice.
- Measure: pinball loss. A difference counts only if its 95% interval (whole days resampled) excludes zero.
"""
import collections
import gzip
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from fleettwin import ships as fi

HERE = Path("data/raw/denmark")
CODE = {"Aarhus": r"AAR|ARHUS", "Copenhagen": r"CPH|COPENH|KOBENH|KBH", "Fredericia": r"FRC|FREDERICIA", "Esbjerg": r"EBJ|ESBJ", "Aalborg": r"AAL|ALB", "Kalundborg": r"KAL",
        "Gothenburg": r"GOT", "Helsingborg": r"HEL(?!SINKI)|HBG", "Malmo": r"MMA|MALM", "Rostock": r"RSK|ROSTOCK", "Lubeck": r"LBC|LUBECK|TRAVE"}
FIRST, DAYS = date(2025, 9, 1), 56
CUT = (datetime(2025, 10, 6, tzinfo=timezone.utc) - fi.EPOCH).total_seconds() / 60
OPEN = (datetime(2025, 9, 1, tzinfo=timezone.utc) - fi.EPOCH).total_seconds() / 60


def mins(s, fmt="%d/%m/%Y %H:%M:%S"):
    try:
        return (datetime.strptime(s, fmt).replace(tzinfo=timezone.utc) - fi.EPOCH).total_seconds() / 60
    except ValueError:
        return None


def arrivals():
    ships = {}
    for i in range(DAYS):
        d = FIRST + timedelta(i)
        base = (datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - fi.EPOCH).total_seconds() / 60
        with gzip.open(HERE / "days" / f"{d}.json.gz", "rt", encoding="utf8") as f:
            for m, s in json.load(f).items():
                t = ships.setdefault(m, dict(imo="", name="", type=s["type"], etas=[], pts=[]))
                t["imo"], t["name"] = t["imo"] or s["imo"], t["name"] or s["name"]
                for said, dest, e in s["etas"]:
                    if not t["etas"] or t["etas"][-1][1:] != (dest, e):          # the same text on the next day is not a new announcement
                        t["etas"].append((mins(said), dest, e))
                t["pts"] += [(base + int(p[0][:2]) * 60 + int(p[0][3:]), *p[1:]) for p in s["pts"]]
    count, out = collections.Counter(), []
    for m, s in ships.items():
        sailing, still = False, None
        for t, port, km, v, status in s["pts"]:
            if not port:
                sailing, still = sailing or v > 3, None
            elif sailing and km <= 6 and 0 <= v < 0.5 and status != "At anchor":
                if still is None or still[1] != port:
                    still = (t, port)
                if t - still[0] >= 60:
                    out.append((still[0], still[1], m))
                    sailing, still = False, None
            else:
                still = None
    calls = []
    for ata, port, m in out:
        count["arrivals"] += 1
        s = ships[m]
        before = [e for e in s["etas"] if e[0] < ata]
        if not before:
            count["no ETA heard"] += 1
            continue
        said, dest, e = before[-1]
        eta = mins(e)
        if not re.search(CODE[port], re.sub(r"[^A-Z>]", "", dest.upper()).split(">")[-1]):
            count["last destination is not this port"] += 1
        elif eta is None or eta <= said:
            count["ETA already past when first heard"] += 1
        elif abs(ata - eta) > fi.CLIP:
            count["more than 48 h off"] += 1
        else:
            count["usable"] += 1
            calls.append(dict(id=len(calls), port="DK-" + port, area="", prev="", kind="tanker" if s["type"] == "Tanker" else "dry cargo", ship=s["imo"] or s["name"] or m,
                              name=s["name"], eta=eta, said=said, ata=ata, known=ata, error=ata - eta))
    return sorted(calls, key=lambda c: (c["said"], c["id"])), count


def loss(y, q):
    d, lv = y[:, None] - q, np.array(fi.QS)
    return np.maximum(lv * d, (lv - 1) * d).mean(1)


def change(new, old, day, boots=4000):
    u, k = np.unique(day, return_inverse=True)
    a, b = np.bincount(k, new), np.bincount(k, old)
    i = np.random.default_rng(0).integers(len(u), size=(boots, len(u)))
    r = 100 * (a[i].sum(1) / b[i].sum(1) - 1)
    return [round(float(x), 1) for x in (100 * (a.sum() / b.sum() - 1), *np.quantile(r, (0.025, 0.975)))]


def main():
    dk, count = arrivals()
    print(dict(count))
    finnish = [c for c in fi.load()[0] if c["known"] < OPEN]
    kinds = {c["ship"]: c["kind"] for c in finnish}
    for c in dk:
        c["kind"] = kinds.get(c["ship"], c["kind"])                    # the real ship type, if the ship has been to Finland
    print("ships also known from Finland:", len({c["ship"] for c in dk} & set(kinds)), "of", len({c["ship"] for c in dk}))
    train, test = [c for c in dk if c["known"] < CUT], [c for c in dk if c["said"] >= CUT]
    print("Finnish training calls", len(finnish), "| Danish training", len(train), "| test", len(test), collections.Counter(c["port"][3:] for c in test).most_common())
    y = lambda cs: np.array([c["error"] for c in cs])

    own = {id(c): x for c, x in zip(dk, fi.features(dk))}               # history from Danish arrivals only
    h, home = fi.History(finnish), {}                                   # history from Finnish arrivals only: nothing learned locally
    for c, x in zip(dk, fi.features(dk)):
        home[id(c)] = np.array([*x[:7], *h.row(c)])
    pick = lambda table, cs: np.array([table[id(c)] for c in cs])

    abroad = fi.Learned().fit(fi.features(finnish), y(finnish), finnish)
    local = fi.Learned().fit(pick(own, train), y(train), train)
    table = fi.LeadTable().fit(None, y(train), train)
    raw = abroad.predict(pick(home, train), train)
    shift = np.array([np.quantile(y(train) - raw[:, i], p) for i, p in enumerate(fi.QS)])
    far = abroad.predict(pick(home, test), test)
    out = {"ETA as announced": np.zeros((len(test), 5)), "Finnish model, unchanged": far, "trained on Danish arrivals": local.predict(pick(own, test), test),
           "(Finnish model, shifted)": np.maximum.accumulate(far + shift, axis=1), "(Danish table by notice)": table.predict(None, test)}
    Y, day = y(test), np.array([int(c["said"] // 1440) for c in test])
    print("test ships: median error", np.median(Y), "abs median", np.median(np.abs(Y)), "notice h median", round(float(np.median([(c["eta"] - c["said"]) / 60 for c in test])), 1))
    ref = {k: loss(Y, q) for k, q in out.items()}
    res = {}
    for k, q in out.items():
        res[k] = dict(loss=round(float(ref[k].mean()), 2), in80=round(100 * float(((Y >= q[:, 0]) & (Y <= q[:, 4])).mean()), 1), before=round(100 * float((Y < q[:, 0]).mean()), 1), after=round(100 * float((Y > q[:, 4]).mean()), 1),
                      median_abs=round(float(np.median(np.abs(Y - q[:, 2]))), 1), vs_announced=change(ref[k], ref["ETA as announced"], day), vs_finnish=change(ref[k], ref["Finnish model, unchanged"], day))
        print(f"{k:28}", res[k])
    # Looked at after the main result: is it only one port, or only the regular ships?
    a, b = ref["trained on Danish arrivals"], ref["Finnish model, unchanged"]
    port, seen = np.array([c["port"][3:] for c in test]), collections.Counter(c["ship"] for c in train)
    regular = np.array([seen[c["ship"]] >= 3 for c in test])
    after = {k: dict(calls=int(s.sum()), change_pct=change(a[s], b[s], day[s])) for k, s in (("without Gothenburg", port != "Gothenburg"), ("ships with 3+ training arrivals", regular), ("other ships", ~regular))}
    ports = {p: dict(calls=int((port == p).sum()), finnish=round(float(b[port == p].mean()), 1), danish=round(float(a[port == p].mean()), 1)) for p in sorted(set(port)) if (port == p).sum() >= 30}
    for k, v in (after | ports).items():
        print(f"  {k:32}", v)
    Path("results/denmark-2025.json").write_text(json.dumps(dict(arrivals=count, train=len(train), test=len(test), models=res, checks=after, ports=ports), indent=1) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
