"""The live forecast test in foreign ports, played with made-up ships."""
import csv
import json
import re
import urllib.error

import pytest

from fleettwin import ports
from fleettwin.ports import HOUR, PORTS, Test, arrival, compare, eta_minutes, heading_for, iso, mins

Test.__test__ = False                                    # a class of the package, not a test case
NOW = mins("2026-12-30T12:00:00Z")
SEA, QUAY = [3.2, 52.0], [4.1, 51.95]


def ship(mmsi=1, eta="12-31 02:00", destination="NL RTM", pos=SEA, sog=12, **kw):
    return dict(geometry=dict(type="Point", coordinates=pos), properties=dict(mmsi=mmsi, imo=9000000 + mmsi, name=f"SHIP {mmsi}", type=70, eta=eta, destination=destination, sog=sog) | kw)


def track(*points):
    return dict(geometry=dict(type="LineString", coordinates=[p[1] for p in points]),
                properties=dict(times=[iso(p[0]) for p in points], sog=[p[2] for p in points], nav_status=[p[3] if len(p) > 3 else 0 for p in points]))


class Sea:
    """Answers like the ship service. `ships` per port, `tracks` per ship; an exception is raised."""

    def __init__(self, ships=(), tracks=None):
        self.ships, self.tracks, self.asked = list(ships), tracks or {}, []

    def __call__(self, url):
        self.asked.append(url)
        if "/track" in url:
            assert re.search(r"from=\d{4}-\d\d-\d\dT\d\d:\d\d:00Z&", url)               # the service refuses times without seconds
            t = self.tracks.get(int(url.split("/vessels/")[1].split("/")[0]))
            if t is None:
                raise urllib.error.HTTPError(url, 404, "unknown", {}, None)
            return t
        return dict(features=self.ships if "47.1" in url else [ship(99, destination="X", pos=[104.0, 3.0])])


def go(folder, now, sea):
    return Test(folder).run(now, fetch=sea, pause=lambda: None)


def rows(folder, name):
    with (folder / f"{name}.csv").open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def test_reading_what_crews_type():
    assert iso(eta_minutes("01-02 06:00", NOW)) == "2027-01-02T06:00Z"          # over the turn of the year
    assert iso(eta_minutes("12-29 06:00", NOW)) == "2026-12-29T06:00Z"
    assert eta_minutes("00-00 24:60", NOW) is None and eta_minutes(None, NOW) is None
    assert heading_for("Rotterdam", "DE HAM > NL RTM") and not heading_for("Rotterdam", "NLRTM>>DEHAM") and not heading_for("Rotterdam", None)
    assert heading_for("Singapore", "SG SIN") and not heading_for("Singapore", "SINES")


def test_forecast_first_then_arrival_and_score(tmp_path):
    assert go(tmp_path, NOW, Sea([ship()])) == []
    assert go(tmp_path, NOW + 60, Sea([ship()])) == []                          # the same ETA again is nothing new
    assert go(tmp_path, NOW + 120, Sea([ship(eta="12-31 05:00")])) == []
    f = rows(tmp_path, "forecasts")
    assert [r["announced"] for r in f] == ["2026-12-31T02:00Z", "2026-12-31T05:00Z"] and [r["made"] for r in f] == [iso(NOW), iso(NOW + 120)]
    eta = mins("2026-12-31T05:00:00Z")
    t = track((eta - 60, SEA, 10), (eta + 20, QUAY, 0.1), (eta + 50, QUAY, 0.0), (eta + 80, QUAY, 0.0))
    go(tmp_path, eta + 90, Sea([ship(eta="12-31 05:00", pos=QUAY, sog=0)], {1: t}))
    a, = rows(tmp_path, "arrivals")
    assert a["arrived"] == iso(eta + 20) and a["announced"] == iso(eta) and a["forecast_made"] == iso(NOW + 120) and float(a["loss_announced"]) == pytest.approx(10)
    b = json.loads((tmp_path / "scoreboard.json").read_text(encoding="utf8"))["ports"]["Rotterdam"]
    assert b["arrivals"] == 1 and b["on_the_way"] == 0 and b["change"] is None
    go(tmp_path, eta + 150, Sea([ship(eta="01-03 05:00", pos=QUAY, sog=0)], {1: t}))
    assert len(rows(tmp_path, "forecasts")) == 2                                # a ship at the quay is not on its way


def test_missed_hours_change_neither_arrival_nor_forecast(tmp_path):
    eta = mins("2026-12-31T02:00:00Z")
    t = track((eta - 60, SEA, 10), (eta + 30, QUAY, 0.1), (eta + 60, QUAY, 0), (eta + 95, QUAY, 0), (eta + 300, QUAY, 9), (eta + 400, SEA, 12))
    go(tmp_path, NOW, Sea([ship()]))
    go(tmp_path, eta + 10 * HOUR, Sea([ship(2)], {1: t}))                       # came and left while the job slept
    a, = rows(tmp_path, "arrivals")
    assert a["arrived"] == iso(eta + 30) and a["forecast_made"] == iso(NOW)
    assert json.loads((tmp_path / "scoreboard.json").read_text(encoding="utf8"))["missed_hours"] == 23


def test_a_forecast_never_uses_what_came_later(tmp_path):
    """An ETA first seen after the ship was in must not be scored."""
    eta = mins("2026-12-31T02:00:00Z")
    go(tmp_path, NOW, Sea([ship()]))
    go(tmp_path, eta - 60, Sea([ship(eta="12-31 01:30")]))
    t = track((eta - 90, QUAY, 0.1), (eta - 60, QUAY, 0), (eta - 20, QUAY, 0))
    go(tmp_path, eta, Sea([ship(eta="12-31 01:30", pos=QUAY, sog=0)], {1: t}))
    assert rows(tmp_path, "arrivals")[0]["forecast_made"] == iso(NOW)


def test_what_counts_as_an_arrival():
    box = PORTS["Rotterdam"]["port"]
    assert arrival(track((0, QUAY, 0), (30, QUAY, 0), (59, QUAY, 0)), box) is None                             # not yet an hour
    assert arrival(track((0, QUAY, 0, 1), (60, QUAY, 0, 1), (120, QUAY, 0, 1)), box) is None                   # at anchor
    assert arrival(track((0, [3.7, 51.95], 0), (90, [3.7, 51.95], 0)), box) is None                            # waiting at sea
    assert arrival(track((0, QUAY, 0), (30, QUAY, 3), (50, QUAY, 0), (110, QUAY, 0)), box) == 50               # moved once more
    assert arrival(dict(geometry=None, properties=dict(times=[], sog=[], nav_status=[])), box) is None


def test_ships_that_do_not_count(tmp_path):
    odd = [ship(1, imo=None), ship(2, type=60), ship(3, eta="12-30 11:00"), ship(4, eta=None), ship(5, destination="GB FXT"), ship(6, pos=QUAY)]
    go(tmp_path, NOW, Sea(odd))
    assert rows(tmp_path, "forecasts") == []
    go(tmp_path, NOW + 60, Sea([ship(1), ship(2)]))
    go(tmp_path, NOW + 120, Sea([ship(1, destination="GB FXT"), ship(2)]))
    go(tmp_path, NOW + 100 * HOUR, Sea([ship(7, destination="GB FXT")]))
    b = json.loads((tmp_path / "scoreboard.json").read_text(encoding="utf8"))["ports"]["Rotterdam"]
    assert b["dropped"] == {"changed destination": 1, "not seen at a quay": 1, "more than 48 h off": 0} and b["on_the_way"] == 0


def test_failures(tmp_path):
    def down(url):
        raise urllib.error.URLError("down")

    def half(url):
        return down(url) if "47.1" in url else Sea()(url)
    assert len(go(tmp_path, NOW, down)) == 2 and not list(tmp_path.iterdir())    # nothing known: nothing written
    go(tmp_path, NOW, Sea([ship()]))
    before = json.loads((tmp_path / "state.json").read_text(encoding="utf8"))["ports"]["Rotterdam"]
    assert len(go(tmp_path, NOW + 60, half)) == 1                                # one port down: the other goes on, this one stays as it was
    after = json.loads((tmp_path / "state.json").read_text(encoding="utf8"))["ports"]
    assert after["Rotterdam"] == before and after["Singapore"]["last"] == iso(NOW + 60)


def test_refused_tracks_are_reported_and_tried_again(tmp_path):
    eta = mins("2026-12-31T02:00:00Z")
    go(tmp_path, NOW, Sea([ship()]))

    def refuse(url):
        if "/track" in url:
            raise urllib.error.HTTPError(url, 400, "bad request", {}, None)
        return Sea([ship(pos=QUAY, sog=0)])(url)
    assert "400" in go(tmp_path, eta + 90, refuse)[0]
    assert go(tmp_path, eta + 150, Sea([ship(pos=QUAY, sog=0)], {1: track((eta, QUAY, 0), (eta + 70, QUAY, 0))})) == []
    assert len(rows(tmp_path, "arrivals")) == 1


def test_local_correction_learns_only_from_earlier_arrivals(tmp_path):
    go(tmp_path, NOW, Sea([ship(500, destination="X")]))
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf8"))
    state["ports"]["Rotterdam"]["seen"] = [[3, 120.0 + i] for i in range(ports.LEARN - 1)]
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf8")
    eta = mins("2026-12-31T02:00:00Z")
    go(tmp_path, NOW, Sea([ship(1)]))
    assert rows(tmp_path, "forecasts")[-1]["local_p50"] == ""                   # one arrival short of starting
    done = {1: track((eta + 130, QUAY, 0), (eta + 200, QUAY, 0))}
    go(tmp_path, eta + 240, Sea([ship(1, pos=QUAY, sog=0), ship(2, eta="12-31 22:00")], done))
    f = rows(tmp_path, "forecasts")[-1]
    assert f["ship"] == "SHIP 2" and f["local_p50"] == ""                       # ship 1 is scored in the same run, but after the forecast
    go(tmp_path, eta + 300, Sea([ship(3, eta="12-31 22:00")]))
    f = rows(tmp_path, "forecasts")[-1]
    late = [mins(f[k]) - mins(f["announced"]) for k in ("local_p10", "local_p25", "local_p50", "local_p75", "local_p90")]
    assert late == sorted(late) and 120 <= late[2] <= 150 and mins(f["p50"]) - mins(f["announced"]) < 30
    assert rows(tmp_path, "arrivals")[0]["loss_local"] == ""


def test_nothing_published_tells_where_a_ship_is(tmp_path):
    go(tmp_path, NOW, Sea([ship()]))
    text = "".join(p.read_text(encoding="utf8") for p in tmp_path.iterdir())
    assert "52.0" not in text and "3.2" not in text and "lat" not in text.replace("latest", "")


def test_no_verdict_too_early():
    r = [dict(arrived=i * 300.0, loss_forecast=8.0 + i % 3, loss_announced=10.0) for i in range(ports.ENOUGH - 1)]
    assert compare(r) is None
    assert compare([dict(x, arrived=x["arrived"] / 10) for x in r * 2]) is None
    c = compare(r + [dict(arrived=ports.ENOUGH * 300.0, loss_forecast=9.0, loss_announced=10.0)])
    assert c["low"] <= c["value"] <= c["high"] < 0
