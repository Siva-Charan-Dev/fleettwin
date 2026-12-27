# Booking hauliers for tanks on ships

## Why this problem

Tank container operators own far more tanks than trucks. HOYER, one of the largest, reports 40,410 tank containers and 1,422
truck units, and names trucking subcontractors, shipping lines and rail operators as the main source of its indirect
emissions ([Company Report 2025](https://www.hoyer-group.com/fileadmin/user_upload/HOYER-Company-Report-2025.pdf), page 3;
[Sustainability Report 2025](https://www.hoyer-group.com/fileadmin/user_upload/Sustainability-Report-2025.pdf), page 12). Its return on
sales was 1.6% (page 4), so small costs per trip matter. This project is not connected to HOYER and uses none of its data.

## What is real

| | |
|---|---|
| Ships, announced arrival, time of the announcement, actual arrival | real: 37,224 usable freight calls, January 2024 to December 2026 |
| Container ships at Helsinki Vuosaari, Kotka Mussalo and Rauma | real |
| Tanks on board (1 to 3 per call), customers, delivery slots, driving times | **simulated** |
| Haulier prices, notice, penalties, trucks per day | **assumed**, below |
| Three hours from arrival until a tank can be collected | **assumed** |

Left out: passenger and other non-freight ships, calls without an announced or actual arrival, 1,779 announcements written after the ship was in, and 25
calls more than 48 hours off. Of the 16 from 2024 and 2025, two have a date months away; most others look like real calls, only four of them late (48 to
52 hours) and one a container ship.

## Haulier terms

| | Fixed | Per km | Notice, free changes until | Late change | Trucks per port and day |
|---|---|---|---|---|---|
| Own truck | 110 | 1.00 | 6 h | 60 | 1 |
| Contract | 120 | 1.10 | 24 h | 120 | 3 |
| Regional | 140 | 1.40 | 8 h | 90 | 3 |
| Spot | 180 | 1.95 | 3 h | 80 | no limit |

A truck waits one hour for free, then 60 per hour, and leaves after four. A wasted trip costs 60% of the price (50% for the own truck). A late
delivery costs 150 plus 40 per hour. These numbers are plausible, not sourced.

## Decisions

- **The comparison is with a good rule, not a weak one.** The margin of the simple rule was tuned on the second half of 2025, separately for every
  what-if check. Once a ship is in, the rule picks trucks with the engine's own logic.
- **Perfect knowledge as the limit.** The same engine, told the true arrival, shows how much any forecast could still gain: 1.4%.
- **Weeks, not tanks, are resampled** for the intervals, because ships in one storm are late together.
- **The planner reads the clock, not the answer.** It learns of an arrival at the first full hour after it. A test checks that two ships differing only
  in their hidden arrival get the same bookings until the first one is in.
- **An overdue ship is not a mystery.** All futures that would already have happened are dropped, and the rest are weighed again.

## An idea that did not survive

The first version assumed the company collects containers with its own trucks. In 23 trial days even perfect knowledge of arrivals brought no measurable gain,
because an own truck can simply do something else first. Uncertainty costs money when a truck is booked in advance from someone else. That is why this
project is about booking.

## Known weaknesses

- Only the last announcement of each ship is archived. Announcements far ahead that never needed correcting look accurate, and corrected ones are missing. The benchmark therefore
  understates uncertainty days ahead, and starts planning late for ships whose time was corrected late.
- 2026 was looked at twice (see the README). `results/booking-first-attempt.json` is the first look.
- Future tanks that are not announced yet do not compete for trucks in the engine's view.
- Return loads, tank cleaning and empty repositioning are not modelled.

## The live test

`src/fleettwin/track.py` runs after the hourly recorder and reads only the files that the recorder saved. It keeps `track/` on the `ship-times` branch:
`tanks.csv`, `decisions.csv`, `results.csv`, `scoreboard.json` and `state.json`, from which the next run continues.

| Situation | What happens |
| --- | --- |
| A ship is announced within three days | Its simulated tanks, customers and due times are fixed then, the same for both planners. A ship already in when first seen is left out |
| The announced time changes | Both see it. The rule books again if its target moves by three hours or more. The due time stays |
| GitHub skips an hour | Nothing is decided for that hour, and the page shows how many were missed. Trucks that came meanwhile are billed as booked |
| The port reports an arrival late | In 2026 half of the arrivals were reported more than 2.5 hours after the fact, a tenth more than 32 hours. A ship lying still within 3 km of the terminal also counts as arrived |
| A truck has waited four hours and nothing is known | It is billed as wasted only if the ship was still seen at sea too late, or once the reported arrival shows it. Until then the tank waits |
| No arrival 72 hours after the announced time | The call counts as cancelled and is dropped for both. The page shows how many |
| A run crashes | The ship data is kept, the bookings stay as they were an hour before |

Replaying made-up ships through the files hour by hour gives exactly the bills of the backtest simulator, because both use the same `Desk` class. Other
tests check that missed hours are never filled in and that two ships differing only in their later arrival get the same decisions until one is in.

Limits: the forecast table is frozen at arrivals before December 2026 and knows nothing of ship positions. Every row carries a code for the exact logic and
table, so a change during the test is visible. Tanks still open are not in the score, so slow cases enter it later than easy ones. The rule was tuned on the archive, where times do
not move; its rebooking threshold of three hours is my choice, not tuned.

## Would more data help? Tested on 2025

`python scripts/try_features.py` forecasts each quarter of 2025 with models that saw only earlier arrivals. The rule, set before the
first run: keep a change only if the loss on container ships clearly falls. 1,349 container calls:

| Change | Forecast loss | 95% interval |
| --- | --- | --- |
| Previous port of the ship | -0.9% | -1.4 to -0.5 |
| How busy the port is | -0.2% | -0.4 to 0.0 |
| Recent delays of the ship and the port | +0.7% (worse) | +0.2 to +1.1 |
| Training on the newest fifth of the calls too | -1.0% | -1.5 to -0.6 |
| Previous port and newest calls together | -1.5% | -2.2 to -0.8 |

The last row was added after seeing the first four. It makes the forecast a little better, but **booking cost does not move**: 0.0%
(-0.2 to +0.2) in the second half of 2025, where knowing every arrival would save 0.8%. So the benchmark model stays as it was, and
2026 was not run again.

What is missing is information, not a better algorithm: how often an ETA has already slipped, and where the ship is now. The hourly job
saves both on the `ship-times` branch (`eta-revisions.csv`, `positions/<month>.csv`). Positions cover only ships within reach of the
Finnish receivers.

## Is the forecast honest? Tested on 2025

`python scripts/check_forecast.py` forecasts each quarter of 2025 from earlier arrivals only. About 10% of ships should come before the 80% range and
10% after it. The rules for a flag were set before the first run and are in the script.

| | Calls | Before the range | After it |
| --- | --- | --- | --- |
| All freight ships | 12,482 | 9.7% | 9.8% |
| Container ships | 1,349 | 9.6% | 10.1% |

Of 30 groups by ship type, port, notice and quarter, three were flagged: Kokkola (5.9% before, 16.0% after), Raahe (5.7% before) and ETAs announced more
than 96 hours ahead (6.5% after). Container ships were also late too often in the first quarter (13.0% after). None of the three booking ports was flagged.

**The worst delays were the weak spot.** The model stops at its 90% point, and beyond it the engine assumes a tail. Among container ships 3.8%, not 2%,
came after the assumed 98% point, and 1.2% after the latest arrival it thought possible. The 1.4% of tanks on ships more than six hours late made up 36%
of the gap to perfect knowledge. That is a handful of ships, so the share is rough.

**A better tail did not book better.** `python scripts/try_tail.py` measures the tail on the newest training calls. The shares then fit (1.9% beyond the
98% point), but booking cost in the second half of 2025 rose by 0.26% (0.04 to 0.48) and late deliveries from 2.1% to 2.8%. The very late ships got
cheaper, but the others got dearer: trucks waited less and more tanks came late. By the rule set beforehand the change was dropped, and 2026 was not run.

## Does the forecast work in another region?

`python scripts/fetch_denmark.py 2025-09-01 56`, then `python scripts/try_denmark.py`. Denmark publishes the radio messages (AIS) of ships in its waters. They hold the
ETA that the crew typed in, and the ship's position shows when it arrived. The rules were set before the first run and are in the script. Eleven ports in
and around Denmark, 1,869 usable arrivals of cargo ships and tankers; trained up to 5 October 2025, tested on 680 arrivals from 6 to 26 October:

| Forecast | Loss (min) | In the 80% range | Median miss | Against the Finnish model |
| --- | --- | --- | --- | --- |
| ETA as announced | 114.9 | | 68 min | +11.3% |
| Finnish model, unchanged | 103.3 | 56% | 64 min | |
| Finnish model, shifted to fit Danish arrivals | 97.5 | 82% | 59 min | -5.6% (-7.2 to -3.5) |
| Same model, trained on 1,174 Danish arrivals | 87.9 | 80% | 57 min | -14.9% (-19.2 to -8.7) |

The Finnish model beats the bare announcement, but abroad it is far too sure of itself. Five weeks of local data repair that. So the method travels; the
trained model does not travel well.

- Gothenburg gives most of the gain. Without it the change is -9.1% (-13.9 to -2.4). Fredericia, with 33 ships, got worse.
- Ships came a median of 42 minutes after the ETA. Part of that may be the way from the pilot station to the quay; the data does not say which one the crew meant.
- 208 of 2,380 arrivals (9%) were more than 48 hours off and left out, by the same rule as in Finland, where it is under 0.1%. Many are probably old
  entries that nobody updated. Real use would be harder than this test.
- Eight weeks in one autumn, and the forecast only: AIS does not tell container ships from other cargo ships, so no trucks were booked here.

## The port test

`src/fleettwin/ports.py` runs after each hourly recording and keeps `forecasts.csv`, `arrivals.csv`, `scoreboard.json` and `state.json` on the `port-times` branch.
It forecasts arrivals only. It books no trucks: AIS does not say which ships carry containers, and few ships announce more than a day ahead.

| Question | Rule, set before the start |
| --- | --- |
| Which ships? | Cargo ships and tankers with an IMO number whose typed destination is the port and whose ETA is still ahead, within about 5 degrees of it |
| Which forecast? | "Learned in Finland": the errors of 26,780 freight arrivals in Finland by notice, without ro-ro ships, whose fixed schedules make far-ahead ETAs look too good. It is simpler than the model of the Danish test |
| Local correction? | From the 30th arrival in a port on, a second forecast shifts each point of that table to fit the newest arrivals there, at most 500. It uses only arrivals already scored |
| When has a ship arrived? | At the first still minute of an hour or more in the harbour, not at anchor, read from its track. So a missed hour does not blur the arrival, but no forecast is made for it |
| What is scored? | The last forecast written before the arrival. More than 48 hours off, a changed destination, or no quay within 48 hours after the ETA: left out and counted on the page |
| When is there a verdict? | After 200 arrivals over four weeks in a port, with a 95% interval that resamples whole days |

A look at 18 ships at the quay on the evening of the start showed that most had berthed about one and a half to four hours after their ETA. Crews probably type the time they meet the
pilot. That is why the local correction was added before the first run, and why the forecast from Finland is expected to do badly here.

Limits: in Singapore many ships only anchor and never reach a quay, so they are left out. A ship that changes its destination on the way is left out too, which may remove
some of the worst delays. Notice is counted from when the job first sees an ETA, not from when the crew typed it. The free service may change or stop. Positions are not
published, because AISHub does not allow passing them on.
