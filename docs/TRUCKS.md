# Part 2: replanning trucks during the day

Once trucks are on the road, things go wrong: a truck fails its check, a trip takes twice as long, a new order comes in.
This engine listens to those events, proposes several plans with an optimiser, tries each against 120 simulated
futures and picks the one that holds up best. Every decision is stored and can be recomputed exactly.

It works on **2,333 real orders of a German forwarder**. Execution (failures, GPS, travel-time noise) is simulated;
[DESIGN.md](DESIGN.md) lists exactly what is real. It has never dispatched a real truck. It runs separately from the
haulier booking in part 1: no public data connects the two.

## Watch it work

```
pip install -e .
fleettwin live --region sample          # no download needed; then open http://127.0.0.1:8080
fleettwin live                          # a real German day, once you have the dataset
```

The control tower plays one day at up to ten simulated minutes per second. Click a truck to break it down, or add
an order anywhere on the map: the engine replans in front of you, and nearest-truck dispatch gets the same trouble
next to it. `site/trucks/` holds a recorded run (day 97, the test day closest to the median result) that needs no server.

"Live" means real orders replayed on a simulated clock. There is no feed from real trucks.

## Results on unseen days

All settings were chosen on earlier training days. Brackets are 95% intervals from resampling whole days.

**Against the real dispatchers (Germany, 35 days, 2,333 orders).** Same orders, same trucks, plan made at the
start of the day. The engine's plans have **21% fewer empty km (14 to 28%)** than the fewest possible with the
trucks the dispatchers chose. The dispatchers may have known things the export does not show, such as trailers or
customer wishes, so treat this as potential, not proven savings. All 35 recorded decisions replayed identically.

**Closed-loop simulation (Germany, same 35 days, 3 random seeds).** Change is against nearest-truck dispatch.

| Policy | Empty km / order | On time | Cost / order | Replan time, median / p95 |
|---|---|---|---|---|
| Nearest truck (greedy) | 54.1 | 69.2% | 310 | instant |
| Cheapest insertion | 40.6 (−25%) | 73.7% | 201 (−35%) | under 0.01 s |
| Solver | 38.0 (−30%) | 79.3% | 136 (−56%) | 0.03 / 0.10 s |
| Solver, lateness priced over quantiles | 40.9 (−24%) | 81.9% | 129 (−58%) | 0.05 / 0.17 s |
| **Digital twin picks the plan** | **37.7 (−30%, −36 to −24)** | **82.6%** | **117 (−62%, −68 to −56)** | **0.87 / 2.41 s** |

Times are on one CPU core per engine with 120 futures per plan, while eight engines ran side by side.

**What the twin adds.** Against the plain solver it lowers cost by **14% (9 to 18%)** and gets 3 points more orders on
time (2 to 4). Empty km are the same within noise (−1%, −4 to +2).

**What did not work as hoped**

- The first twin sent the work of a broken truck to a shared pool. On these test days its gain over the solver was 8%
  in a two-seed run, with an interval that included zero. The current twin replans inside each simulated future. That
  change was chosen on 41 training days, but it is the second twin measured on the same test days.
- Better cost was paid for with time: the slowest 5% of replans went from 1.2 to 2.4 s on one core. The gain against
  the dispatchers' plans went from 22% to 21%, where the new plans drive 1% more empty km for 4% fewer late minutes.
- The RL policy runs a solver in 643 decisions instead of the plain solver's 2,276, but does not beat it: cost
  +5% (−7 to +19%) and 2 points fewer orders on time.

**Other regions, cost against nearest-truck dispatch**

| Region | Solver | Twin |
|---|---|---|
| Germany, tanker scenario (simulated products, cleaning, ADR; 35 days) | −57% | −66% |
| India, Karnataka (7 days) | −41% | −45% |
| India, Maharashtra (7 days) | −26% | −33% |
| India, Tamil Nadu (7 days) | −69% | −70% |

**Travel times (7,421 real Indian trips from later dates).** Mean absolute error is 81 minutes door to door; the routing
engine alone is off by 207. The P90 forecast covered 88% of trips. The recorded weeks have no real drift, so drift was
stress-tested by slowing every trip by 35%: P90 coverage fell to 63–68%, and recalibration brought it back to
86–89% from the next day on.

### Kubernetes

```
docker build -t fleettwin:local .
kubectl apply -f k8s/worker.yaml                 # stateless workers, autoscaler, disruption budget
python scripts/cluster_check.py http://<service> # same numbers as an in-process run, or it fails
kubectl apply -f k8s/engine.yaml                 # needs knowledge-germany.pkl on its volume
```

CI (`.github/workflows/ci.yml`) does this in a `kind` cluster and deletes a pod mid-run.

### Crash recovery

The engine writes every event to an append-only journal before acting on it, and rebuilds its state from there.
`python scripts/crash_test.py` kills a real engine process in the middle of a German day, starts a new one and
checks that trucks, orders and state digest are the same.

