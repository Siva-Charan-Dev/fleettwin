"""All tunables in one place. Times are minutes, distances are kilometres."""
from dataclasses import dataclass


@dataclass(frozen=True)
class CostWeights:
    """One cost function shared by the solver, the twin and the benchmark."""
    empty_km: float = 1.0
    late_min: float = 1.0
    late_order: float = 40.0


@dataclass(frozen=True)
class WorldConfig:
    """The simulated parts of the world. Everything else comes from the trip records."""
    slack_min: float = 60.0       # India only: promised time = ready + typical duration + uniform slack
    slack_max: float = 300.0
    fail_base: float = 0.01       # pre-trip inspection failure probability...
    fail_per_age: float = 0.004   # ...plus this much per year of truck age
    ping_every: float = 15.0
    adr_share: float = 0.7        # trucks approved for dangerous goods (tanker scenario only)


@dataclass(frozen=True)
class BookingConfig:
    """German booking times are not in the export, so they are simulated."""
    same_day: float = 0.4         # share of orders that arrive during the day
    window: tuple = (300.0, 840.0)
    notice: float = 30.0          # earliest pickup after booking


@dataclass(frozen=True)
class TransportConfig:
    """How badly the event stream misbehaves."""
    mean_delay: float = 1.0
    slow_prob: float = 0.05
    slow_max: float = 20.0
    dup_prob: float = 0.05


@dataclass(frozen=True)
class EngineConfig:
    debounce: float = 10.0        # min simulated minutes between replans
    heartbeat: float = 60.0
    scenarios: int = 120
    risk_aversion: float = 0.3    # score = mean + risk_aversion * (CVaR90 - mean)
    solver_solutions: int = 8     # OR-Tools solution limit, not wall clock: keeps replay exact
    polish_rounds: int = 60       # large-neighbourhood search rounds after OR-Tools
    lookahead: float = 180.0      # how far ahead the twin samples unseen demand
    recourse: str = "insert"       # how the twin reacts inside a future: "pool" or "insert"
    material_delay: float = 20.0
    weights: CostWeights = CostWeights()

