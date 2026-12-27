"""Operating rules shared by the world, the solver and the twin. They travel inside the
network JSON, so a region is data, not code.

rules = dict(hos=bool, service=minutes, buffer=float, clean=None | dict(minutes, fee))

hos      EU 561/2006, simplified: 45 min break per 4.5 h driving, 11 h rest per 9 h driving.
service  loading plus unloading time per order, minutes.
buffer   how many expected driving times before pickup a truck should set off.
clean    tank cleaning between products (simulated scenario, see docs/DESIGN.md).
"""
BREAK_AFTER, BREAK, DAY_DRIVE, REST = 270.0, 45.0, 540.0, 660.0
FOOD, HAZARDOUS = {0}, {2, 3}            # product groups: 0 food-grade, 1 general, 2 and 3 dangerous goods
PRODUCT_MIX = (0.3, 0.35, 0.2, 0.15)


def elapsed(rules, mins: float, duty: float) -> tuple[float, float]:
    """(clock time, driving time since last daily rest) after driving `mins`."""
    if not rules["hos"]:
        return mins, 0.0
    total = duty + mins
    rests = int(total / DAY_DRIVE)
    breaks = max(0, int(total / BREAK_AFTER) - int(duty / BREAK_AFTER) - rests)
    return mins + rests * REST + breaks * BREAK, total - rests * DAY_DRIVE


def cleaning(rules, tank, product) -> tuple[float, float]:
    """(minutes, fee) to make a tank that last held `tank` ready for `product`."""
    c = rules["clean"]
    if c is None or tank is None or product is None or tank == product:
        return 0.0, 0.0
    k = 2.0 if product in FOOD else 1.0
    return c["minutes"] * k, c["fee"] * k


def allowed(truck: dict, order: dict) -> bool:
    """Dangerous goods need a truck and driver with ADR approval."""
    return truck.get("adr", True) or order.get("product") not in HAZARDOUS
