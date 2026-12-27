# Resume text

List it under **Personal projects**. Every number comes from `results/`. The savings are simulated; keep that word.

**fleettwin: booking trucks for ships that may be late** (Python, scikit-learn, SciPy, OR-Tools, FastAPI, JavaScript)
Live: https://siva-charan-dev.github.io/fleettwin/ · Code: https://github.com/Siva-Charan-Dev/fleettwin

- Forecast arrival ranges for container ships from 3 years of real port calls (37,000 freight arrivals) and built an engine that decides which
  haulier to book, for when, and when to rebook.
- Tested on 1,208 real 2026 ship arrivals with simulated bookings: 4.6% lower cost than the best tuned rule (95% interval 4.1 to 5.1%), late deliveries down from 5.8% to
  2.5%, closing 78% of the gap to perfect information.
- Built a public page that runs the engine's calculation in the browser on live ship data and grades its own forecasts on every new arrival.
- Runs a public live test: an hourly job books simulated trucks for real ships before they arrive, commits every decision, and scores the engine against the
  simple rule on the page. (Add a result only once the page gives a verdict.)
- Built a second engine that replans trucks during the day: 21% fewer empty kilometres than real dispatchers' truck assignments on 2,333 German orders
  (planned, not driven), with crash recovery and exact replay of decisions.

**One line:** Decides when to book a truck for a ship that may be late; 4.6% cheaper than the best simple rule on 1,208 real arrivals (simulated bookings).

## Good to tell in an interview

- **It lost first.** The first 2026 run was 3.5% worse than a simple rule, even with perfect knowledge. That ruled out the forecast and pointed to the planning: every tank was counting
  on the same cheap truck.
- **The data looked too good.** Early announcements seemed accurate to 25 minutes. Most of them were ferries on fixed schedules, and the archive also overwrites
  every corrected time. The forecast now learns from container ships only, and a recorder collects the missing corrections.
- **An idea was dropped on evidence.** With own trucks, even perfect arrival times saved nothing measurable, so the project moved to booking outside hauliers.

Kubernetes: the CI test in a small cluster passes, also while a pod is deleted. Say "tested in a Kubernetes cluster in CI", not "running in production".
