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
calls more than 48 hours off, which look like broken records.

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
