# fleettwin

A replanning engine for truck fleets. It listens to late, duplicated and out-of-order events, proposes several
plans with an optimiser, tries each one against many simulated futures, and picks the plan that holds up best.
Every recommendation is recorded and can be recomputed exactly.

Built to work in any country: a region is a data loader plus a set of rules. Two real datasets are included as
regions: a **German forwarder's TMS export** (main benchmark) and **Indian trip records** with real durations.

> Personal project. It has never dispatched a real truck. Orders, places and the dispatchers' truck choices are
> real; execution (failures, GPS, German travel-time noise) is simulated. [docs/DESIGN.md](docs/DESIGN.md) lists
> exactly which is which.

## Watch it work

```
pip install -e .
fleettwin live --region sample          # no download needed; then open http://127.0.0.1:8080
fleettwin live                          # a real German day, once you have the dataset
```

The control tower plays one day at up to ten simulated minutes per second. Click a truck to break it down, or add
an order anywhere on the map: the engine replans in front of you, and nearest-truck dispatch gets the same trouble
next to it. `site/` holds a recorded run (day 97, the test day closest to the median result) that needs no server; `.github/workflows/pages.yml` publishes it with
GitHub Pages (Settings, Pages, Source: GitHub Actions).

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

## Run it

```
pip install -e ".[dev]"
pytest                                  # tests on real data skip themselves until you download it
fleettwin live | record                  # control tower; static demo page
fleettwin benchmark --region germany    # also: germany/tanker, india/Karnataka, or all
fleettwin shadow                        # against the dispatchers' real plans
fleettwin eta | drift | rl-train | rl-eval
fleettwin worker --port 8001            # twin worker
fleettwin engine --port 8000            # engine API, shadow mode; set TWIN_WORKERS=http://host:8001
```

### Get the data

The datasets are not in this repository. Put them here:

| File | Source | Terms |
|---|---|---|
| `data/raw/dt_dispo/dataset_hdv_order_data.csv` | [Zenodo 19052657](https://zenodo.org/records/19052657) | Apache 2.0 |
| `data/raw/delhivery/delhivery_data.csv.zip` | [DelhiveryCaseStudy](https://github.com/iamjaspreetsingh/DelhiveryCaseStudy) | no licence stated: do not redistribute |
| `data/raw/geonames/IN.zip` | [GeoNames postcodes](https://download.geonames.org/export/zip/) | CC BY 4.0 |

Winkler T, Brödel M, Heindl L, Klein N, Paper A. *Heavy commercial vehicles' disposition: Anonymized dataset of
German truck freight transport order trips (DT-DISPO).* Data in Brief 67:113019, 2026.
[doi:10.1016/j.dib.2026.113019](https://doi.org/10.1016/j.dib.2026.113019). Postcode data © GeoNames.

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

## Layout

| Path | What it does |
|---|---|
| `state.py`, `events.py` | live fleet state from an unreliable stream |
| `eta.py`, `drift.py` | travel-time quantiles, recalibration when they drift |
| `solver.py`, `rules.py` | plan proposals; driver hours, tank cleaning, ADR |
| `twin.py`, `executor.py`, `service.py` | simulated futures, in process or on workers |
| `engine.py`, `audit.py`, `journal.py` | decisions, hash-chained log, replay, crash recovery |
| `live.py`, `web/index.html` | control tower and recorded demo |
| `shadow.py`, `rl.py`, `bench.py` | real dispatchers, learned replanning, benchmark |
| `germany.py`, `india.py`, `regions.py` | the two regions |
