"""Danish AIS, one day at a time: download, keep cargo ships' ETAs and their minutes near ports, delete the file.

    python scripts/fetch_denmark.py 2025-09-01 56

About 34 GB pass through, 20 MB stay in data/raw/denmark/days. Finished days are skipped, so it can be restarted.
Source: historical AIS data of the Danish Maritime Authority."""
import csv
import gzip
import io
import json
import math
import sys
import time
import urllib.request
import zipfile
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path

HERE = Path("data/raw/denmark")
BASE = "http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com/"
PORTS = {"Aarhus": (56.15, 10.25), "Copenhagen": (55.70, 12.62), "Fredericia": (55.56, 9.75), "Esbjerg": (55.47, 8.43), "Aalborg": (57.04, 10.05), "Kalundborg": (55.67, 11.08),
         "Gothenburg": (57.69, 11.85), "Helsingborg": (56.03, 12.69), "Malmo": (55.62, 13.00), "Rostock": (54.15, 12.10), "Lubeck": (53.93, 10.87)}   # Kiel left out: ships stop there for the canal
KM = 10


def near(lat, lon):
    for p, (a, b) in PORTS.items():
        if abs(lat - a) < 0.1 and abs(lon - b) < 0.2:
            d = 111.2 * math.hypot(lat - a, (lon - b) * math.cos(math.radians(a)))
            if d <= KM:
                return p, round(d, 1)


def read(path):
    """Per ship: who it is, every (time first heard, destination, ETA), and one point a minute near a port or every 10 minutes elsewhere."""
    ships, n = {}, 0
    with zipfile.ZipFile(path) as z:
        name = [x for x in z.namelist() if x.endswith(".csv")][0]
        with io.TextIOWrapper(z.open(name), encoding="utf8", errors="replace") as f:
            cols = [c.strip().lstrip("# ") for c in next(f).split(",")]
            T, M, LA, LO, NS, SOG, IMO, NM, ST, LEN, DE, ET = (cols.index(k) for k in ("Timestamp", "MMSI", "Latitude", "Longitude", "Navigational status", "SOG", "IMO", "Name", "Ship type", "Length", "Destination", "ETA"))
            for line in f:
                n += 1
                if ",Cargo," not in line and ",Tanker," not in line:
                    continue
                r = next(csv.reader([line]))
                if len(r) != len(cols) or r[ST] not in ("Cargo", "Tanker"):
                    continue
                s = ships.get(r[M])
                if s is None:
                    s = ships[r[M]] = dict(imo="", name="", type=r[ST], length="", etas=[], pts=[], last="", ten="")
                for k, i in (("imo", IMO), ("name", NM), ("length", LEN)):
                    if not s[k] and r[i] not in ("", "Unknown"):
                        s[k] = r[i]
                if r[ET] and (not s["etas"] or s["etas"][-1][1:] != [r[DE], r[ET]]):
                    s["etas"].append([r[T], r[DE], r[ET]])
                minute = r[T][11:16]
                if minute == s["last"]:
                    continue
                s["last"] = minute
                try:
                    la, lo, v = float(r[LA]), float(r[LO]), float(r[SOG])
                except ValueError:
                    continue
                p = near(la, lo)
                if p:
                    s["pts"].append([minute, p[0], p[1], v, r[NS]])
                elif minute[:4] != s["ten"]:
                    s["ten"] = minute[:4]
                    s["pts"].append([minute, "", 0, v, ""])
    for s in ships.values():
        del s["last"], s["ten"]
    return ships, n


def day(d):
    out, z = HERE / "days" / f"{d}.json.gz", HERE / f"aisdk-{d}.zip"
    if out.exists():
        return f"{d} done before"
    t0 = time.time()
    for attempt in range(3):
        try:
            if not z.exists():
                part = z.with_suffix(".part")
                with urllib.request.urlopen(BASE + z.name, timeout=60) as r, part.open("wb") as f:
                    size = int(r.headers["Content-Length"])
                    while b := r.read(1 << 20):
                        f.write(b)
                if part.stat().st_size != size:
                    raise OSError("cut short")
                part.replace(z)
            t1 = time.time()
            ships, n = read(z)
            tmp = out.with_suffix(".tmp")
            with gzip.open(tmp, "wt", encoding="utf8") as f:
                json.dump(ships, f)
            tmp.replace(out)
            z.unlink()
            return f"{d} {n:,} rows, {len(ships)} ships, {out.stat().st_size / 1e6:.1f} MB kept, download {t1 - t0:.0f} s, reading {time.time() - t1:.0f} s"
        except Exception as e:
            err = repr(e)[:150]
            z.unlink(missing_ok=True)
            time.sleep(10)
    return f"{d} FAILED {err}"


if __name__ == "__main__":
    first, n = date.fromisoformat(sys.argv[1]), int(sys.argv[2])
    (HERE / "days").mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(2) as ex:                     # two days at once: one can read while the other downloads
        for m in ex.map(day, [str(first + timedelta(i)) for i in range(n)]):
            print(m, flush=True)
    print("DONE", len(list((HERE / "days").glob("*.json.gz"))), "days")
