import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from record_etas import DAYS, FREIGHT, POS, add, freight_calls, position_rows  # noqa: E402

from fleettwin.ships import KINDS  # noqa: E402


def call(i, mmsi, eta, ata=None):
    return dict(portCallId=i, mmsi=mmsi, portAreaDetails=[dict(eta=eta, ata=ata)])


def seen_at(mmsi, ms=1798372845304):
    return dict(mmsi=mmsi, geometry=dict(coordinates=[25.0, 59.5]), properties=dict(timestampExternal=ms, sog=12.1, cog=80.0, navStat=0))


def test_all_freight_types_once_and_never_a_cut_off_answer():
    assert FREIGHT == set(KINDS)
    now, one = datetime(2026, 12, 27, tzinfo=timezone.utc), [dict(portCallId=i, vesselTypeCode=t) for i, t in enumerate((20, 50, 70, 80))]
    asked = []
    assert [p["portCallId"] for p in freight_calls(now, lambda url: asked.append(url) or dict(portCalls=one))] == [1, 2, 3]
    assert len(asked) == len(DAYS) - 1
    with pytest.raises(RuntimeError):
        freight_calls(now, lambda url: dict(portCalls=one * 250))


def test_only_ships_on_their_way_with_their_next_call():
    calls = [call(1, 11, "2026-12-29"), call(2, 11, "2026-12-28"), call(3, 22, "2026-12-27", ata="2026-12-27"), call(4, 0, "2026-12-28")]
    rows = position_rows(calls, [seen_at(11), seen_at(22), seen_at(0), seen_at(99)])
    assert rows == [["2026-12-27T12:00:45Z", "11", "2", "59.5", "25.0", "12.1", "80.0", "0"]]


def test_a_call_without_mmsi_is_found_by_imo_number():
    c = dict(call(5, 0, "2026-12-28"), imoLloyds=9387592)
    assert [r[1:3] for r in position_rows([c], [seen_at(33)], [dict(imo=9387592, mmsi=33), dict(imo=0, mmsi=44)])] == [["33", "5"]]
    assert position_rows([c], [seen_at(33)]) == []


def test_a_position_is_saved_once(tmp_path):
    path, rows = tmp_path / "positions" / "2026-12.csv", position_rows([call(2, 11, "2026-12-28")], [seen_at(11)])
    assert [add(path, POS, rows, key=2), add(path, POS, rows, key=2)] == [1, 0]
    later = position_rows([call(2, 11, "2026-12-28")], [seen_at(11, 1798376445304)])
    assert add(path, POS, later, key=2) == 1
    assert len(path.read_text().splitlines()) == 3
