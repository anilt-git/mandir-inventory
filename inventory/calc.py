"""Stock and consumption maths. No database or web code, so it is easy to test.

The rules:
* Stock now  = last count + everything received since that count.
* Consumed   = previous count + received since then - new count.
* An item with no earlier count is assumed to start from zero.
* If a count is higher than expected, nothing was "consumed". The surplus is
  opening stock on the first count, and unexplained extra on later ones.
* On the same date, entries are taken in the order they were typed in.
* Usage between two counts is spread evenly over the days between them, which
  is how it is divided into weeks, months or a custom range. The exception is
  stock that hadn't arrived yet: it is only used from the day it was received.
* So for any dates: stock at start + received + found in audits - used = stock at end.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

ZERO = Decimal(0)
DAY = timedelta(days=1)


@dataclass
class Period:
    """A stretch of days before a count, and what was used in them."""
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
    received: list = field(default_factory=list)  # (date, quantity)
    found: list = field(default_factory=list)  # (date, quantity) a count found beyond what was expected

    def stock_on(self, day):
        """Estimated stock at the end of a day, or None before anything was recorded."""
        arrived = self.received + self.found
        if not any(d <= day for d, _ in arrived) and not any(p.first_day <= day for p in self.periods):
            return None
        return total_between(arrived, date.min, day) - consumed_between(self.periods, date.min, day)

    def weekly_use(self, start, end):
        """Average used per week over the part of the range that counts cover."""
        # A first count with no usage only sets the starting point, so it isn't averaged in.
        known = self.periods[1:] if self.periods and not self.periods[0].consumed else self.periods
        if not known:
            return None
        days = (min(end, self.last_count) - max(start, known[0].first_day)).days + 1
        return consumed_between(self.periods, start, end) * 7 / days if days > 0 else None


def build_history(receipts, counts):
    """receipts: (date, created_at, quantity); counts: (date, created_at, quantity, count_id)."""
    events = [(d, at, 0, qty, None) for d, at, qty in receipts]
    events += [(d, at, 1, qty, cid) for d, at, qty, cid in counts]
    events.sort(key=lambda e: e[:3])

    h = History()
    first_day = None
    opening, arrivals = ZERO, []  # stock at the last count, and what came in after it
    for day, _, is_count, qty, count_id in events:
        if first_day is None:
            first_day = day
        if not is_count:
            h.stock += qty
            h.received.append((day, qty))
            arrivals.append((day, qty))
            continue
        if h.last_count is None:
            h.opening_count = count_id
        h.expected[count_id] = h.stock
        if qty > h.stock:
            h.found.append((day, qty - h.stock))
        h.periods += spread(min(first_day, day), day, max(h.stock - qty, ZERO), opening, arrivals)
        opening, arrivals = qty, []
        h.stock = qty
        h.last_count = day
        first_day = day + DAY
    return h


def spread(first_day, last_day, used, opening, arrivals):
    """Spread usage evenly, but never use more than had arrived by then."""
    starts = sorted({first_day} | {d for d, _ in arrivals if first_day < d <= last_day})
    periods, available, left = [], opening, used
    for i, start in enumerate(starts):
        end = starts[i + 1] - DAY if i + 1 < len(starts) else last_day
        available += sum((q for d, q in arrivals if d == start or (i == 0 and d < start)), ZERO)
        days = (end - start).days + 1
        amount = left if end == last_day else min(available, left * days / ((last_day - start).days + 1))
        periods.append(Period(start, end, amount))
        available -= amount
        left -= amount
    return periods


def total_between(dated, start, end):
    return sum((qty for d, qty in dated if start <= d <= end), ZERO)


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
