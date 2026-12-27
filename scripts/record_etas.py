"""Saves every announced arrival time of container ships, including the ones that are corrected later.

    python scripts/record_etas.py [file]

The public archive overwrites a ship's ETA when it changes, so nobody can look up how wrong the
earlier announcements were. Run every hour, this builds that missing history. Rows are only added.
Source: Fintraffic / digitraffic.fi, licence CC BY 4.0.
"""
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fetch_ships import API, get  # noqa: E402

COLS = ["portCallId", "vesselName", "imoLloyds", "portToVisit", "portAreaCode", "eta", "etaTimestamp", "ata"]


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "results/eta-revisions.csv")
    now, iso = datetime.now(timezone.utc), "%Y-%m-%dT%H:%M:%SZ"
    span = [(now + timedelta(days=d)).strftime(iso) for d in (-3, 10, -120)]
    calls = get(f"{API}/v1/port-calls?vesselTypeCode=50&etaFrom={span[0]}&etaTo={span[1]}&from={span[2]}")["portCalls"]
    new = [[str(p.get(k) or "") for k in COLS[:4]] + [str(a.get(k) or "") for k in COLS[4:]] for p in calls for a in p["portAreaDetails"] if a.get("eta")]
    seen = set()
    if out.exists():
        with out.open(encoding="utf8", newline="") as f:
            seen = {tuple(r) for r in csv.reader(f)}
    fresh = [r for r in new if tuple(r) not in seen]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if not seen:
            w.writerow(COLS)
        w.writerows(fresh)
    print(len(fresh), "new announcements or arrivals")


if __name__ == "__main__":
    main()
