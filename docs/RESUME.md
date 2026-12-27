# Resume text

List it under **Personal projects**. Every number comes from `results/`.

**Fleet replanning engine with a digital twin** (Python, OR-Tools, scikit-learn, FastAPI, Docker, Kubernetes manifests)

- Built an event-driven fleet replanning engine combining probabilistic ETA models, constraint optimisation and
  parallel simulation; in simulation on 2,333 real German freight orders it cut empty kilometres by 30% and cost by
  62% against nearest-truck dispatch, replanning in 0.9 s (median).
- Designed a digital twin that replans inside each of 120 simulated futures; it lowered the cost score by 14% (95%
  interval 9–18%) against the optimiser alone on 35 unseen days.
- Compared its plans with real dispatchers' truck assignments over 35 unseen days: 21% fewer empty kilometres
  (95% interval 14–28%), with every decision audited and exactly replayable.
- Made event handling converge under late, duplicated and out-of-order messages (property-based tests), and kept
  simulation results identical when a worker was killed mid-run.
- Built a live control tower (server-sent events, canvas map) for injecting breakdowns and orders, and a durable event
  journal that restored an identical fleet state after the engine process was killed.

Say "running on Kubernetes" only after the CI job has passed on GitHub.
