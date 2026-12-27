"""Road network. Real recorded distances where the data has the pair, a fitted
estimate from coordinates elsewhere. A place is [latitude, longitude, code], anywhere in the world; the
network is plain JSON so it travels inside a snapshot."""
import math
import statistics

EMPTY, CARTING, FTL = 0, 1, 2          # leg kinds
HOUR_BUCKETS = 8
MIN_BUCKETS = 6
_EDGES = (15, 25, 40, 70, 150)


def crow(p, q) -> float:
    """Great-circle kilometres."""
    a, b = math.radians(p[0]), math.radians(q[0])
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(math.radians(q[1] - p[1]) / 2) ** 2
    return 12742.0 * math.asin(min(1.0, math.sqrt(h)))


def hour_bucket(t: float) -> int:
    return int((t / 60.0) % 24 // 3)


def min_bucket(m: float) -> int:
    for i, e in enumerate(_EDGES):
        if m < e:
            return i
    return len(_EDGES)


def fit_network(legs, pos, rules, typical) -> dict:
    """Log-linear fits crow -> km and km -> routing minutes, plus the recorded pairs."""
    def line(xs, ys):
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
        return my - b * mx, b

    pairs: dict = {}
    for g in legs:
        pairs.setdefault(g["a"] + ">" + g["b"], []).append((g["km"], g["mins"]))
    a1, b1 = line([math.log(max(1.0, crow(pos[g["a"]], pos[g["b"]]))) for g in legs], [math.log(g["km"]) for g in legs])
    a2, b2 = line([math.log(g["km"]) for g in legs], [math.log(g["mins"]) for g in legs])
    return dict(pairs={k: [statistics.median(c) for c in zip(*v)] for k, v in pairs.items()}, fit=[a1, b1, a2, b2], rules=rules, typical=typical,
                places={c: [round(pos[c][0], 6), round(pos[c][1], 6), c] for c in sorted({g[k] for g in legs for k in "ab"})})


def road(net, a, b) -> tuple[float, float]:
    """(kilometres, routing-engine minutes) from a to b."""
    if a[2] == b[2]:
        return 0.0, 0.0
    cache = net.get("cache")
    if cache is None:
        return _road(net, a, b)
    key = (a[2], b[2])
    if key not in cache:
        cache[key] = _road(net, a, b)
    return cache[key]


def _road(net, a, b):
    p = net["pairs"].get(a[2] + ">" + b[2]) or net["pairs"].get(b[2] + ">" + a[2])
    if p:
        return p[0], p[1]
    a1, b1, a2, b2 = net["fit"]
    k = math.exp(a1 + b1 * math.log(max(1.0, crow(a, b))))
    return k, math.exp(a2 + b2 * math.log(k))


def km(net, a, b) -> float:
    return road(net, a, b)[0]
