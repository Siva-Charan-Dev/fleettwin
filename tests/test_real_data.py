"""Checks on the real datasets. Skipped where they have not been downloaded (for example in CI)."""
import pytest

from fleettwin import germany, india

pytestmark = pytest.mark.skipif(not (germany.PATH.exists() and (india.RAW / "delhivery/delhivery_data.csv.zip").exists()), reason="datasets not downloaded")


@pytest.fixture(scope="module")
def de():
    from fleettwin.regions import load_region
    return load_region("germany")


def test_german_export_reads_completely():
    trips = germany.read_trips()
    assert len(trips) == 8690 and len({g["day"] for g in trips}) == 128
    assert all(g["due"] > g["ready"] and g["mins"] > 0 for g in trips)


def test_train_and_test_days_do_not_overlap(de):
    assert max(de.train_days) < min(de.test_days)


def test_trucks_start_where_they_really_ended(de):
    trips, day = germany.read_trips(), de.day(100)
    first = germany.day_trips(trips, 100)
    k = sorted({g["truck"] for g in first})[0]
    prev = [g for g in trips if g["truck"] == k and g["day"] < 100][-1]
    assert day.starts[0][2] == prev["b"]


def test_orders_can_be_booked_in_time(de):
    for d in de.test_days[:5]:
        for o in de.day(d).orders:
            assert 0 <= o["created"] < o["due"] and o["ready"] >= 0


def test_eta_never_sees_later_trips():
    ds = india.load()
    assert max(g["start"] + g["total"] for g in ds.train) < min(g["created"] for g in ds.test)
