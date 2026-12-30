from datetime import date, datetime
from decimal import Decimal as D

from inventory.calc import buckets, build_history, consumed_between


def at(hour):
    return datetime(2026, 1, 1, hour)


def test_stock_and_consumption():
    h = build_history([(date(2026, 1, 1), at(1), D(100)), (date(2026, 1, 10), at(3), D(50))],
                      [(date(2026, 1, 8), at(2), D(70), 1), (date(2026, 1, 22), at(4), D(40), 2)])
    assert h.stock == 40
    assert [p.consumed for p in h.periods] == [30, 80]
    assert h.expected == {1: 100, 2: 120}


def test_received_after_last_count_adds_to_stock_without_usage():
    h = build_history([(date(2026, 1, 9), at(3), D("12.5"))], [(date(2026, 1, 8), at(2), D(70), 1)])
    assert h.stock == D("82.5")
    assert sum(p.consumed for p in h.periods) == 0


def test_same_day_uses_entry_order():
    day = date(2026, 1, 8)
    before = build_history([(day, at(1), D(10))], [(day, at(2), D(10), 1)])
    after = build_history([(day, at(3), D(10))], [(day, at(2), D(10), 1)])
    assert (before.stock, after.stock) == (10, 20)


def test_count_above_expected_is_never_negative_usage():
    h = build_history([], [(date(2026, 1, 1), at(1), D(50), 1), (date(2026, 1, 8), at(2), D(60), 2)])
    assert [p.consumed for p in h.periods] == [0, 0]
    assert h.opening_count == 1


def test_backdated_count_is_slotted_into_date_order():
    h = build_history([], [(date(2026, 1, 1), at(1), D(50), 1), (date(2026, 1, 15), at(2), D(10), 2),
                           (date(2026, 1, 8), at(3), D(30), 3)])
    assert h.stock == 10
    assert [p.consumed for p in h.periods] == [0, 20, 20]


def test_usage_is_spread_over_days_and_adds_up():
    h = build_history([], [(date(2026, 1, 1), at(1), D(140), 1), (date(2026, 1, 15), at(2), D(0), 2)])
    assert consumed_between(h.periods, date(2026, 1, 2), date(2026, 1, 8)) == 70
    assert consumed_between(h.periods, date(2026, 1, 16), date(2026, 2, 1)) == 0
    for by in ("week", "month"):
        parts = [consumed_between(h.periods, a, b) for a, b in buckets(date(2026, 1, 1), date(2026, 2, 10), by)]
        assert sum(parts) == 140


def test_buckets_cover_every_day_once():
    weeks = buckets(date(2025, 12, 31), date(2026, 1, 12), "week")
    assert weeks == [(date(2025, 12, 31), date(2026, 1, 4)), (date(2026, 1, 5), date(2026, 1, 11)),
                     (date(2026, 1, 12), date(2026, 1, 12))]
    months = buckets(date(2025, 12, 31), date(2026, 2, 28), "month")
    assert months == [(date(2025, 12, 31), date(2025, 12, 31)), (date(2026, 1, 1), date(2026, 1, 31)),
                      (date(2026, 2, 1), date(2026, 2, 28))]
