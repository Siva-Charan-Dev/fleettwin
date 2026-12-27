# The ship says 14:00. When should the truck come?

**[Open the live page](https://siva-charan-dev.github.io/fleettwin/)**

A tank container is on a ship at sea. Someone has to book a truck to collect it. Book early and the cheap haulier comes, but may wait
for a late ship and charge for it. Book after arrival and only the expensive haulier can still come.

fleettwin learns how far announced arrival times can be trusted from **three years of real port calls**, then decides
which haulier to book, for when, and when to change the booking.

[![Live page: container ships heading for Finland, their likely arrival, and which haulier to book](docs/live.jpg)](https://siva-charan-dev.github.io/fleettwin/)

The page reads real ships from Finland's open traffic service in your browser, shows when each one will
probably arrive and lets you book a truck for it. It also grades its own forecast on every ship that arrived after its training
ended. To run it on your own computer: `python -m http.server -d site`.

> Personal project. The ships and their arrivals are real. The tanks, customers and haulier terms are assumptions, because no
> public data links ships to truck bookings. No company uses this or gave data for it.

## Result

1,208 real container ship arrivals in 2026, about 2,400 simulated tanks, three random seeds. Everything was chosen on 2025 data.

| How trucks are booked | Cost per tank | Late deliveries | Against the best simple rule |
|---|---|---|---|
| At the announced time, no margin | 477 | 2.1% | +5.2% |
| Only after the ship is in | 472 | 5.8% | +4.3% |
| **Best simple rule:** announced time + 6 h | 453 | 5.8% | |
| Engine that believes the announcement | 444 | 1.9% | −2.1% |
| **Engine with the arrival forecast** | **432** | **2.5%** | **−4.6%** (95% interval −5.1 to −4.1) |
| Engine that knows the true arrival | 426 | 1.7% | −5.9%, the limit |

The engine closes **78% of the gap** between the best simple rule and perfect knowledge. It stays ahead (−1.8% to −4.9%)
when waiting costs half or double, trucks are scarcer, changes are free or expensive, or delivery slots are tight or loose.

## It lost first

The [first run on 2026](results/booking-first-attempt.json) was **3.5% worse** than the simple rule. It lost even when told
the true arrival times, so the forecast was not to blame. Every tank was putting off its booking because "our own cheap truck will be free
later", and there is one such truck a day. The fix makes waiting use up a truck too, and shares scarce trucks between all
tanks with an exact assignment. I found and fixed it on 2025 data, then ran 2026 a second time. So the table above is a second
look at the test year, not a first.

## How it works

1. **How late will it be?** Gradient-boosted quantiles of (actual − announced) arrival, from how long ago the time was announced,
   the ship's and port's record and the season. A model for 2026 sees only arrivals reported before 2026. The 80% range held
   80% of container ships. A plain table by notice time is nearly as good (−4.4% instead of −4.6%), so the live page uses that.
2. **What does each option cost?** Every haulier and pickup hour is priced against 24 equally likely arrivals: price, waiting,
   a wasted trip if the truck gives up, late delivery. "Book nothing yet" is priced the same way.
3. **Who gets the scarce trucks?** A minimum-cost assignment over all open tanks, repeated every hour. As time passes without
   the ship, the likely arrival moves and bookings are changed if that pays.

**Does it work elsewhere?** On 680 arrivals around Denmark the Finnish model still beat the announced time by 10%, but its 80% range held only 56% of ships.
Trained on five weeks of Danish data it held 80%, and the loss fell by another 15%. [The test](docs/BOOKING.md#does-the-forecast-work-in-another-region).

[docs/BOOKING.md](docs/BOOKING.md) has the assumptions, the haulier terms and the known weaknesses.

## The live test

A backtest can fool its author, so the engine is now also tested on ships that have not arrived yet. Every hour a GitHub job takes the real container
ships due within three days, gives each one to three simulated tanks, and lets both planners book: the engine, and the rule "announced time + 6 hours".
Each decision is [committed in the hour it is made](https://github.com/Siva-Charan-Dev/fleettwin/commits/ship-times/track). Once the tank is
collected, both get their bill, and the [live page](https://siva-charan-dev.github.io/fleettwin/) shows the score, whoever is ahead. It gives no verdict before 100 tanks over four weeks.
It started on 27 December 2026. [How it handles missed hours, late reports and cancelled ships](docs/BOOKING.md#the-live-test).

A second job tests **only the forecast in ports it has never seen**. For cargo ships and tankers heading for Rotterdam and Singapore it
[commits a forecast before the ship is in](https://github.com/Siva-Charan-Dev/fleettwin/commits/port-times) and scores it at the quay: the forecast from Finland, and the
same with a correction learned from earlier arrivals in that port. It started on 27 December 2026 and gives no verdict before 200 arrivals over four weeks in a port. [How it works](docs/BOOKING.md#the-port-test).

## What to be careful about

- **The archive keeps only the last announced time of each ship.** Earlier times that were corrected are lost, so real uncertainty
  days ahead is larger than this data shows. An hourly GitHub job now collects the missing
  revisions and the positions of all freight ships on their way on the `ship-times` branch (data: Fintraffic / digitraffic.fi, CC BY 4.0).
- **Very late ships are the weak spot.** The forecast is honest for most groups of ships, but the engine expects the worst delays too rarely. A better tail
  did not book better, so it was left out: [the checks](docs/BOOKING.md#is-the-forecast-honest-tested-on-2025).
- Costs depend on made-up haulier terms. The comparison between plans means more than the level.
- Handling is a fixed three hours from arrival to a tank that can be collected.

## Part 2: when trucks are already on the road

A second engine replans a forwarder's trucks when one breaks down or an order comes in, by testing plans against simulated futures. On 2,333 real
German orders its plans had **21% fewer empty km** (14 to 28%) than the best possible with the trucks the dispatchers chose. It has a live control tower,
survives a crash and can replay every decision. See [docs/TRUCKS.md](docs/TRUCKS.md).

## Run it

```
pip install -e ".[dev]"
pytest                                   # tests that need the data skip themselves
python scripts/fetch_ships.py            # real port calls since 2024, a few minutes
fleettwin booking                        # the table above, about 5 minutes on 8 cores
fleettwin forecast                       # refresh the live page's forecast
fleettwin live --region sample           # part 2 without any download
```

### Publish your own copy of the page

Repository Settings, Pages, Source: **GitHub Actions**. `.github/workflows/pages.yml` then publishes `site/`. There is no server and no key.

### Data

| Data | Source | Terms |
|---|---|---|
| Port calls, ports, ship positions | [Fintraffic / digitraffic.fi](https://www.digitraffic.fi/en/marine-traffic/) | [CC 4.0 BY](https://creativecommons.org/licenses/by/4.0/); filtered and combined with a forecast here |
| Ship messages (AIS) around Denmark, for one test | [Danish Maritime Authority](https://www.dma.dk/safety-at-sea/navigational-information/ais-data) | [free use with credit](https://dma.dk/safety-at-sea/navigational-information/download-data/conditions-for-the-use-of-data); only results are kept here |
| Ships near Rotterdam and Singapore, live | [Open Waters AIS](https://openwaters.io/ais/), with data from [AISHub](https://www.aishub.net) contributors | free for non-commercial use; no positions are stored here |
| `data/raw/dt_dispo/dataset_hdv_order_data.csv` | [Zenodo 19052657](https://zenodo.org/records/19052657) | Apache 2.0 |
| `data/raw/delhivery/delhivery_data.csv.zip` | [DelhiveryCaseStudy](https://github.com/iamjaspreetsingh/DelhiveryCaseStudy) | no licence stated: do not redistribute |
| `data/raw/geonames/IN.zip` | [GeoNames postcodes](https://download.geonames.org/export/zip/) | CC BY 4.0 |

The last three are only for part 2 and are not in this repository. Winkler T, Brödel M, Heindl L, Klein N, Paper A. *Heavy commercial vehicles' disposition: Anonymized dataset of
German truck freight transport order trips (DT-DISPO).* Data in Brief 67:113019, 2026.
[doi:10.1016/j.dib.2026.113019](https://doi.org/10.1016/j.dib.2026.113019). Postcode data © GeoNames.

## Code

| Path | What it does |
|---|---|
| `ships.py` | port calls, clean-up, arrival forecast |
| `booking.py`, `shipbench.py` | options, assignment, simulation; the 2026 test |
| `track.py` | the live test: books every hour, saves decisions, keeps score |
| `ports.py` | the port test: forecasts for Rotterdam and Singapore, scored at the quay |
| `site/` | the live page; `booking.js` is tested against the Python engine |
| `state.py`, `solver.py`, `twin.py`, `engine.py`, `live.py` and the rest | part 2, see [docs/TRUCKS.md](docs/TRUCKS.md) |
