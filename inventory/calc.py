"""Stock and consumption maths. No database or web code, so it is easy to test.

The rules:
* Stock now  = last count + everything received since that count.
* Consumed   = previous count + received since then - new count.
* An item with no earlier count is assumed to start from zero.
* If a count is higher than expected, nothing was "consumed". The surplus is
  opening stock on the first count, and unexplained extra on later ones.
* On the same date, entries are taken in the order they were typed in.
* Usage between two counts is spread evenly over the days between them, which
  is how it is divided into weeks, months or a custom range.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

ZERO = Decimal(0)
DAY = timedelta(days=1)


@dataclass
class Period:
    """The days covered by one count, and what was used in them."""
    first_day: date
    last_day: date
    consumed: Decimal


@dataclass
class History:
    stock: Decimal = ZERO
    last_count: date | None = None
    periods: list = field(default_factory=list)
    expected: dict = field(default_factory=dict)  # count id -> stock expected just before it
    opening_count: int | None = None  # id of the first count


def build_history(receipts, counts):
    """receipts: (date, created_at, quantity); counts: (date, created_at, quantity, count_id)."""
    events = [(d, at, 0, qty, None) for d, at, qty in receipts]
    events += [(d, at, 1, qty, cid) for d, at, qty, cid in counts]
    events.sort(key=lambda e: e[:3])

    h = History()
    first_day = None
    for day, _, is_count, qty, count_id in events:
        if first_day is None:
            first_day = day
        if not is_count:
            h.stock += qty
            continue
        if h.last_count is None:
            h.opening_count = count_id
        h.expected[count_id] = h.stock
        h.periods.append(Period(min(first_day, day), day, max(h.stock - qty, ZERO)))
        h.stock = qty
        h.last_count = day
        first_day = day + DAY
    return h


def consumed_between(periods, start, end):
    total = ZERO
    for p in periods:
        overlap = (min(end, p.last_day) - max(start, p.first_day)).days + 1
        if overlap > 0:
            total += p.consumed * overlap / ((p.last_day - p.first_day).days + 1)
    return total


def buckets(start, end, by):
    """Split a date range into weeks (starting Monday) or calendar months."""
    out = []
    day = start
    while day <= end:
        if by == "month":
            next_start = (day.replace(day=1) + timedelta(days=32)).replace(day=1)
        else:
            next_start = day + timedelta(days=7 - day.weekday())
        out.append((day, min(next_start - DAY, end)))
        day = next_start
    return out
