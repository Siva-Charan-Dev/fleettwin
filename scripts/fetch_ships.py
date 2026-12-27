"""Fetches Finnish port calls (planned and actual ship arrivals) and the port list.

    python scripts/fetch_ships.py [first day] [last day]

Source: Fintraffic / digitraffic.fi, licence CC BY 4.0. Only the fields listed below are kept;
names of people and free text are never written to disk.
"""
import csv
import gzip
import io
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

API = "https://meri.digitraffic.fi/api/port-call"
AIS = "https://meri.digitraffic.fi/api/ais"
OUT = Path("data/raw/ships")
CALL = ["portCallId", "portToVisit", "prevPort", "nextPort", "vesselTypeCode", "imoLloyds", "mmsi", "vesselName", "arrivalWithCargo", "discharge"]
AREA = ["portAreaCode", "berthCode", "eta", "etaTimestamp", "etaSource", "ata", "ataTimestamp", "ataSource", "etd", "atd"]


def get(url):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", "Digitraffic-User": "port-call-reader"})
    for wait in (2, 10, 30, None):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                b = r.read()
                return json.loads(gzip.decompress(b) if r.headers.get("Content-Encoding") == "gzip" else b)
        except OSError:
            if wait is None:
                raise
            time.sleep(wait)


def window(span):
    a, b = span
    t = time.time()
    calls = get(f"{API}/v1/port-calls?ataFrom={a}T00:00:00Z&ataTo={b}T00:00:00Z&from=2015-01-01T00:00:00Z")["portCalls"]
    rows = [[p.get(k) for k in CALL] + [d.get(k) for k in AREA] for p in calls for d in p["portAreaDetails"]]
    time.sleep(max(0.0, 2.0 - time.time() + t))              # at most 60 requests a minute with two threads
    if len(calls) >= 1000:
        raise RuntimeError(f"{a}: too many calls for one request")
    return rows


def main():
    first = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date(2024, 1, 1)
    last = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date.today()
    OUT.mkdir(parents=True, exist_ok=True)
    spans, d = [], first
    while d < last:
        spans.append((d, min(last, d + timedelta(days=7))))
        d += timedelta(days=7)
    with ThreadPoolExecutor(2) as ex:
        rows = {(r[0], r[10], r[11], r[15]): r for part in ex.map(window, spans) for r in part}      # windows may share a call
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CALL + AREA)
    w.writerows(sorted(rows.values(), key=lambda r: (str(r[15]), r[0])))
    (OUT / "port_calls.csv.gz").write_bytes(gzip.compress(buf.getvalue().encode(), mtime=0))
    (OUT / "ports.json").write_text(json.dumps(get(f"{API}/v2/ports"), ensure_ascii=False), encoding="utf8")
    print(len(rows), "arrivals", first, "to", last)


if __name__ == "__main__":
    main()
