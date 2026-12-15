"""Tests for spreading a task's hours over its working days (engine/workload.py).

Monday 2026-11-02 is the first day in every test; the calendar is Monday to Friday.
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from engine import Calendar, spread_hours

MON = date(2026, 11, 2)


def day(offset: int) -> date:
    return MON + timedelta(days=offset)


def cal(*holidays: date) -> Calendar:
    return Calendar(working_weekdays={0, 1, 2, 3, 4}, holidays=set(holidays))


def test_twelve_hours_over_three_days_is_four_a_day():
    # The example in how-it-works.md, section 6.
    assert spread_hours(MON, day(2), Decimal(12), cal()) == {
        MON: Decimal(4), day(1): Decimal(4), day(2): Decimal(4)}


def test_weekend_and_holiday_get_nothing():
    # Thursday to Tuesday, with Monday a holiday: Thu, Fri and Tue share the hours.
    shares = spread_hours(day(3), day(8), Decimal(24), cal(day(7)))
    assert shares == {day(3): Decimal(8), day(4): Decimal(8), day(8): Decimal(8)}


def test_one_day_under_eight_hours():
    assert spread_hours(MON, MON, Decimal(5), cal()) == {MON: Decimal(5)}


def test_uneven_shares_add_up_to_the_total():
    # A 2.5-day estimate at 8 hours a day: 20 hours over the 3 days the engine gives it.
    shares = spread_hours(MON, day(2), Decimal(20), cal())
    assert sum(shares.values()) == Decimal(20)
    assert max(shares.values()) - min(shares.values()) < Decimal("0.001")


def test_zero_hours_still_lists_the_days():
    assert spread_hours(MON, day(1), Decimal(0), cal()) == {MON: Decimal(0), day(1): Decimal(0)}


def test_no_working_days():
    assert spread_hours(day(5), day(6), Decimal(8), cal()) == {}


def test_bad_input():
    with pytest.raises(ValueError):
        spread_hours(day(1), MON, Decimal(8), cal())
    with pytest.raises(ValueError):
        spread_hours(MON, MON, Decimal(-1), cal())
