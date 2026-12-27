# Design of part 2, replanning trucks

Part 1, booking hauliers for ships, is in [BOOKING.md](BOOKING.md).

## Flow

```
TMS / telematics ──events──▶ FleetState ──snapshot──▶ propose ──plans──▶ twin workers ──costs──▶ choose ──▶ plan
 (late, duplicated,          (converges in            (OR-Tools +         (same futures            │
  out of order)               any order)               local search)       for every plan)         ▼
                                                                                              audit log (replayable)
```

A **snapshot** is plain JSON holding everything a decision depends on: trucks, open orders, travel-time
table, road network, operating rules, risk rates and settings. Workers get only the snapshot, so they are
stateless. The audit log stores it, so any decision can be recomputed exactly.

## What is real and what is simulated

| | Germany (main) | India (second region) |
|---|---|---|
| Orders, places, distances | real (places shifted 5–10 km by the publisher) | real |
| Time windows | real | simulated deadline |
| Booking time | **simulated** (60% known at midnight, the rest during the day) | real |
| Truck starting point | real (its last recorded drop-off) | simulated |
| Which truck the dispatchers chose | real | not in the data |
| Actual travel times | **not in the data**: spread borrowed from India, see below | real |
| Loading time, 30 min per order | **simulated** | included in the real durations |
| Truck failures and repairs, GPS, driver messages | **simulated** | **simulated** |
| Products, tank cleaning, ADR | **simulated**, tanker scenario only | not used |

**Travel times in Germany.** The export has routed truck times but no actual ones. The engine and the world
both use the *relative* spread of real Indian trips (actual ÷ typical for that trip length), with place and
hour effects removed. The engine learns it from trips before 27 Sep 2018; the world draws from trips after.
This says how uncertain a trip is, not how German traffic behaves. A TMS export with arrival times removes
the assumption.

**Loading time.** 60 minutes made only 55% of the dispatchers' own single-day tours (training days) fit
their windows; 30 minutes makes 65% fit. Even with zero loading time only 80% fit, so the
recorded windows are soft in practice. Compare lateness between policies; do not read it as an absolute.

**Left out of the German data.** Forwarder 2 (22,661 trips) runs everything from one depot, so its empty
kilometres hardly depend on the plan. Trips without a recorded truck (7.6% of forwarder 1) are dropped,
because the fleet that carried them is unknown.

## Decisions

- **State.** Each field is a last-write-wins register versioned by (event time, sequence). Any order and any
  number of duplicates give the same state, checked with property-based tests. Events more than 6 hours late are
  counted and dropped.
- **Travel times.** Gradient-boosted quantiles (P10 to P90) of actual ÷ routed time, conformally shifted on the
  newest training trips and compiled into a lookup table, so a worker needs no ML library to sample.
- **Drift.** When P50 or P90 coverage leaves its band, two challengers are built from recent trips: the current
  model recalibrated, and one trained from scratch. The better one replaces the champion only if it wins on
  newer trips. An earlier version tried only training from scratch and never won.
- **Proposals.** `solver_p50/p75/p90` plan with calmer or more cautious travel times. `hedged` prices lateness
  over four quantiles. `keep` repairs the current plan. OR-Tools gives the first plan; ruin-and-recreate then
  works on the true cost, which includes driver rest and late fees.
- **Twin.** Every plan meets the same sampled futures: travel times, failures, repairs, orders not yet
  booked. Inside a future the twin replans too: a new order, or the work of a broken truck, goes where it is
  cheapest to insert, judged on expected travel times. The twin never peeks at the delays it is about to meet. Score = mean + 0.3 × (worst-10% mean − mean).
- **Driver hours.** EU 561/2006 simplified: 45 minutes per 4.5 h of driving, 11 h per 9 h. Weekly limits,
  split rests and night work are not modelled.
- **Budgets are counts, not seconds.** Solver and search stop after a fixed number of steps, so a replay on a
  slower machine gives the same plan.
- **Recovery.** The engine appends each delivery to a SQLite journal before acting, and rebuilds its state from it.
  One writer per region, so one file does the job of one Kafka partition.
- **Control tower.** One thread owns two identical worlds, one per policy, and publishes finished frames. Web requests
  only read frames or queue commands. The simulated clock waits while the engine thinks.
- **RL.** Fitted Q iteration picks hold / repair / solve / full at each trigger. Reward is minus cost minus a fee
  per action (0 / 1 / 5 / 15) that stands for compute and for disturbing drivers.
- **Cost.** 1 per empty km, 1 per late minute, 40 per late order, plus cleaning fees. These weights were set
  before any test-day run.

## Adding a country

Write a loader that returns a `Region` (see `germany.py`, about 60 lines, and `regions.py`): trips with latitude,
longitude, window, routed distance and time, plus `rules` for driver hours, loading and cleaning. Places are
plain latitude and longitude and distances are great-circle, so nothing depends on a map projection. Times are
minutes after local midnight, so one region should be one time zone. Sea and rail legs are not modelled here.

## Not verified here

The Kubernetes manifests and the CI job were written on a machine without Docker or a cluster. The worker
protocol, retries and a killed worker were tested with real HTTP processes; the manifests were only parsed
and cross-checked. The CI workflow runs the same check in a `kind` cluster, including deleting a pod.
