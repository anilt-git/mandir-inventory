import random
from datetime import date, datetime, timedelta
from decimal import Decimal as D

from inventory.calc import buckets, build_history, consumed_between, total_between


def at(hour):
    return datetime(2026, 1, 1, hour)


def test_stock_and_consumption():
    h = build_history([(date(2026, 1, 1), at(1), D(100)), (date(2026, 1, 10), at(3), D(50))],
                      [(date(2026, 1, 8), at(2), D(70), 1), (date(2026, 1, 22), at(4), D(40), 2)])
    assert h.stock == 40
    assert consumed_between(h.periods, date(2026, 1, 1), date(2026, 1, 8)) == 30
    assert round(consumed_between(h.periods, date(2026, 1, 9), date(2026, 1, 22)), 9) == 80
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


def test_stock_is_not_used_before_it_arrives():
    h = build_history([(date(2026, 1, 11), at(2), D(100))],
                      [(date(2026, 1, 1), at(1), D(0), 1), (date(2026, 1, 12), at(3), D(0), 2)])
    assert h.stock_on(date(2026, 1, 10)) == 0
    assert h.stock_on(date(2026, 1, 11)) == 50
    assert h.stock_on(date(2026, 1, 12)) == 0


def test_stock_on_a_date_before_any_records():
    h = build_history([], [(date(2026, 1, 5), at(1), D(30), 1)])
    assert (h.stock_on(date(2026, 1, 4)), h.stock_on(date(2026, 1, 5)), h.stock_on(date(2027, 1, 1))) == (None, 30, 30)


def test_random_histories_always_add_up():
    rng, start = random.Random(1), date(2026, 1, 1)
    for _ in range(300):
        order = iter(range(100))
        events = lambda n: [(start + timedelta(days=rng.randint(0, 40)), datetime(2026, 1, 1) + timedelta(hours=next(order)),
                             D(rng.randint(0, 60))) for _ in range(n)]
        receipts = events(rng.randint(0, 8))
        counts = [(*e, i) for i, e in enumerate(events(rng.randint(0, 6)))]
        h = build_history(receipts, counts)
        levels = [h.stock_on(start + timedelta(days=n)) or D(0) for n in range(-1, 42)]
        assert min(levels) > D("-0.000001")
        assert abs(levels[-1] - h.stock) < D("0.000001")
        for day in {c[0] for c in counts}:  # on audit days the estimate equals what was counted
            last = max(c for c in counts if c[0] == day)
            later = sum(r[2] for r in receipts if r[0] == day and r[1] > last[1])
            assert abs(h.stock_on(day) - last[2] - later) < D("0.000001")
        for a, b in ((0, 41), (5, 20), (17, 17)):
            first, last_day = start + timedelta(days=a), start + timedelta(days=b)
            moved = (total_between(h.received, first, last_day) + total_between(h.found, first, last_day)
                     - consumed_between(h.periods, first, last_day))
            assert abs(levels[a] + moved - levels[b + 1]) < D("0.000001")
