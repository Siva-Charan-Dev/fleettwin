import pytest

from fleettwin.geo import crow
from fleettwin.rules import allowed, cleaning, elapsed

HOS = dict(hos=True)


@pytest.mark.parametrize("mins, clock", [(200, 200), (300, 345), (539, 584), (600, 600 + 45 + 660), (1200, 1200 + 2 * 660 + 2 * 45)])
def test_driving_and_rest_times(mins, clock):
    assert elapsed(HOS, mins, 0.0)[0] == clock


def test_duty_carries_over_between_legs():
    a, duty = elapsed(HOS, 300, 0.0)
    b, _ = elapsed(HOS, 300, duty)
    assert a + b == elapsed(HOS, 600, 0.0)[0]


def test_no_rules_means_plain_driving_time():
    assert elapsed(dict(hos=False), 2000, 0.0) == (2000, 0.0)


def test_cleaning_only_when_the_product_changes():
    r = dict(clean=dict(minutes=90, fee=60))
    assert cleaning(r, 1, 1) == (0, 0) and cleaning(r, None, 2) == (0, 0)
    assert cleaning(r, 1, 2) == (90, 60) and cleaning(r, 1, 0) == (180, 120)
    assert cleaning(dict(clean=None), 1, 2) == (0, 0)


def test_dangerous_goods_need_adr():
    assert not allowed(dict(adr=False), dict(product=2)) and allowed(dict(adr=True), dict(product=2)) and allowed({}, {})


def test_distances_work_anywhere():
    assert crow((51.92, 4.48), (29.76, -95.37)) == pytest.approx(8070, rel=0.02)       # Rotterdam to Houston
    assert crow((-17.0, 179.9), (-17.0, -179.9)) < 25                                  # across the date line
