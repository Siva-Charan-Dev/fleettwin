"""The page calculates bookings in the browser. It has to agree with the Python engine."""
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from fleettwin.booking import HANDLING, HAULIERS, HOUR, PLENTY, futures, on_arrival, slot_costs

SITE = Path(__file__).parent.parent / "site"


def cases():
    f = json.loads((SITE / "forecast.json").read_text(encoding="utf8"))
    spot = [h for h in HAULIERS if h.trucks >= PLENTY]
    for i, (now, km, slack) in enumerate([(3000, 80, 3), (5000, 230, 6), (5900, 420, 2), (6100, 150, 24), (6060, 35, 1)]):
        q, eta, drive = np.array(f["errors"][i]), 6000.0, km / 65 * 60 + 45
        t = dict(eta=eta, q=q, arrival=1e9, km=km, drive=drive, due=eta + HANDLING + drive + slack * HOUR)
        arrivals = futures(t, now)
        ready, slot = arrivals + HANDLING, np.array([7200.0, 7800.0])
        yield dict(q=q.tolist(), eta=eta, now=now, tank=dict(km=km, drive=drive, due=t["due"]), arrivals=arrivals.tolist(),
                   booked=[slot_costs(t, h, slot, ready, spot).tolist() for h in HAULIERS], later=[float(on_arrival(t, ready, [h]).mean()) for h in HAULIERS])


CHECK = """
const bad = [];
for (const c of cases) {
  const a = futures(c.q, c.eta, c.now), o = booking(f, c.tank, a, c.now), near = (x, y) => Math.abs(x - y) < 1e-6 * Math.max(1, Math.abs(y));
  a.forEach((x, i) => near(x, c.arrivals[i]) || bad.push(['arrival', x, c.arrivals[i]]));
  o.forEach((x, i) => { near(x.later, c.later[i]) || bad.push(['later', x.later, c.later[i]]);
    [7200, 7800].forEach((s, j) => { const p = x.slots.find(q => q[0] === s); if (p && !near(p[1], c.booked[i][j])) bad.push([x.h.name, s, p[1], c.booked[i][j]]); }); });
}
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_page_and_engine_agree():
    code = (SITE / "booking.js").read_text(encoding="utf8") + f"const f={(SITE / 'forecast.json').read_text(encoding='utf8')}, cases={json.dumps(list(cases()))};" + CHECK + "console.log(JSON.stringify(bad))"
    out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, check=True, encoding="utf8").stdout
    assert json.loads(out) == []


def test_page_uses_the_current_hauliers():
    f = json.loads((SITE / "forecast.json").read_text(encoding="utf8"))
    assert f["hauliers"] == [vars(h) for h in HAULIERS] and f["handling"] == HANDLING
