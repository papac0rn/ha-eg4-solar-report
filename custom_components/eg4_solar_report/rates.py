"""Electricity prices that change with the time of day. Plain Python, no Home Assistant imports.

Utilities publish time-of-use plans as a few named rates ("On-peak, weekdays 2 PM to 8 PM, May to October") plus "all
other hours", so that is how they are entered: a list of rates, and the plain import rate for every hour left over.
Where two rates cover the same hour, the one higher in the list counts.

A plan comes down to one table of hours per month, for weekdays and for weekends. That is also how the public database
of US utility rates (OpenEI) stores them. Which table applies goes by the day the hour itself falls on: a weekday rate
from 11 PM to 7 AM ends at midnight on Friday.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

DAY_MIN = 24 * 60
OTHER_HOURS = "Other hours"
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
               "November", "December"]

DAYS_ALL = "all"
DAYS_WEEKDAYS = "weekdays"
DAYS_WEEKENDS = "weekends"
DAY_CHOICES = [DAYS_ALL, DAYS_WEEKDAYS, DAYS_WEEKENDS]

OBSERVED_NONE = "none"
OBSERVED_SUNDAY = "sunday"
OBSERVED_BOTH = "both"
OBSERVED_CHOICES = [OBSERVED_NONE, OBSERVED_SUNDAY, OBSERVED_BOTH]

# Holidays on a fixed date: (month, day). Only these can fall on a weekend
FIXED_HOLIDAYS = {
    "new_year": (1, 1), "juneteenth": (6, 19), "independence": (7, 4), "veterans": (11, 11),
    "christmas_eve": (12, 24), "christmas": (12, 25),
}
# Holidays on the nth weekday (Monday = 0) of a month; -1 is the last one
FLOATING_HOLIDAYS = {
    "mlk": (1, 0, 3), "presidents": (2, 0, 3), "memorial": (5, 0, -1), "labor": (9, 0, 1), "columbus": (10, 0, 2),
    "thanksgiving": (11, 3, 4),
}
HOLIDAY_NAMES = {
    "new_year": "New Year's Day", "mlk": "Martin Luther King Jr. Day", "presidents": "Presidents' Day",
    "good_friday": "Good Friday", "memorial": "Memorial Day", "juneteenth": "Juneteenth",
    "independence": "Independence Day", "labor": "Labor Day", "columbus": "Columbus Day / Indigenous Peoples' Day",
    "veterans": "Veterans Day", "thanksgiving": "Thanksgiving Day", "day_after_thanksgiving": "Day after Thanksgiving",
    "christmas_eve": "Christmas Eve", "christmas": "Christmas Day",
}
HOLIDAYS = list(HOLIDAY_NAMES)
OBSERVED_TEXT = {
    OBSERVED_NONE: "", OBSERVED_SUNDAY: "If one falls on a Sunday, the Monday after counts too.",
    OBSERVED_BOTH: "If one falls on a Sunday, the Monday after counts too; on a Saturday, the Friday before.",
}


@dataclass(frozen=True)
class Rate:
    """One price. `credit` is what a kWh sent to the grid earns at that time."""

    name: str
    price: float
    credit: float


def cents(price: float) -> str:
    return f"{round(price * 100, 2):g}¢"


def amount(value: Any) -> float | None:
    """A typed price as a number. None if it was left empty; ValueError if it isn't a number."""
    if value is None or str(value).strip() == "":
        return None
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"not a price: {value}")
    return number


def minutes(value: Any) -> int:
    """Minutes after midnight for "HH:MM" or "HH:MM:SS"."""
    hour, minute = str(value).split(":")[:2]
    return (int(hour) * 60 + int(minute)) % DAY_MIN


def _clock(minute: int) -> str:
    hour, rest = divmod(minute % DAY_MIN, 60)
    if rest == 0 and hour in (0, 12):
        return "noon" if hour else "midnight"
    return f"{hour % 12 or 12}{f':{rest:02d}' if rest else ''} {'PM' if hour >= 12 else 'AM'}"


def _easter(year: int) -> date:
    """Easter Sunday in the Gregorian calendar (the anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    month, day = divmod(h + k - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    if n < 0:
        last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - weekday) % 7)
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def holiday_dates(year: int, chosen: Iterable[str], observed: str = OBSERVED_NONE) -> set[date]:
    """The dates of the chosen holidays, with the weekday a utility observes instead if it does that."""
    out: set[date] = set()
    for key in chosen:
        if key in FIXED_HOLIDAYS:
            day = date(year, *FIXED_HOLIDAYS[key])
            out.add(day)
            if day.weekday() == 6 and observed in (OBSERVED_SUNDAY, OBSERVED_BOTH):
                out.add(day + timedelta(days=1))
            elif day.weekday() == 5 and observed == OBSERVED_BOTH:
                out.add(day - timedelta(days=1))
        elif key in FLOATING_HOLIDAYS:
            out.add(_nth_weekday(year, *FLOATING_HOLIDAYS[key]))
        elif key == "day_after_thanksgiving":
            out.add(_nth_weekday(year, *FLOATING_HOLIDAYS["thanksgiving"]) + timedelta(days=1))
        elif key == "good_friday":
            out.add(_easter(year) - timedelta(days=2))
    return out


Span = tuple[int, int, int]  # from minute, to minute, position in Prices.rates
Part = tuple[int, int, Rate]


class Prices:
    """What a kWh costs and earns at any moment. Without time-of-use rates it is the same all day."""

    def __init__(
        self,
        import_rate: float,
        export_credit: float,
        windows: Sequence[Mapping[str, Any]] = (),
        holidays: Iterable[str] = (),
        observed: str = OBSERVED_NONE,
    ) -> None:
        self.time_of_use = bool(windows)
        self.rates: list[Rate] = []
        covers: list[tuple[int, int, str, set[int]]] = []
        for w in windows:
            credit = amount(w.get("credit"))
            self.rates.append(Rate(str(w["name"]).strip(), float(w["price"]),
                                   export_credit if credit is None else credit))
            covers.append((minutes(w["start"]), minutes(w["end"]), w.get("days") or DAYS_ALL,
                           {int(m) for m in w.get("months") or ()} or set(range(1, 13))))
        # Last, so it takes whatever is left over
        self.rates.append(Rate(OTHER_HOURS if windows else "", import_rate, export_credit))
        self._holidays, self._observed = tuple(holidays), observed
        self._holiday_years: dict[int, set[date]] = {}
        self._tables = {(month, weekend): self._table(covers, month, weekend)
                        for month in range(1, 13) for weekend in (False, True)}

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> Prices:
        tou = settings.get("time_of_use") or {}
        return cls(float(settings.get("import_rate") or 0), float(settings.get("export_credit") or 0),
                   tou.get("rates") or (), tou.get("holidays") or (), tou.get("observed") or OBSERVED_NONE)

    @staticmethod
    def _table(covers: Sequence[tuple[int, int, str, set[int]]], month: int, weekend: bool) -> list[Span]:
        """The day from midnight to midnight, cut up by which rate counts."""
        kind = DAYS_WEEKENDS if weekend else DAYS_WEEKDAYS
        today = [(k, a, b) for k, (a, b, days, months) in enumerate(covers) if days in (DAYS_ALL, kind) and month in months]
        cuts = sorted({0, DAY_MIN, *(m for _k, a, b in today for m in (a, b))})
        out: list[Span] = []
        for lo, hi in zip(cuts, cuts[1:]):
            # The same start and end is the whole day; an end before the start runs past midnight
            k = next((k for k, a, b in today if a == b or (a <= lo < b if a < b else lo >= a or lo < b)), len(covers))
            if out and out[-1][2] == k:
                out[-1] = (out[-1][0], hi, k)
            else:
                out.append((lo, hi, k))
        return out

    def _spans(self, day: date) -> list[Span]:
        if day.year not in self._holiday_years:
            # New Year's Day on a Saturday can be observed on December 31 of the year before
            self._holiday_years[day.year] = (holiday_dates(day.year, self._holidays, self._observed)
                                             | holiday_dates(day.year + 1, self._holidays, self._observed))
        return self._tables[day.month, day.weekday() >= 5 or day in self._holiday_years[day.year]]

    def at(self, t: datetime) -> Rate:
        spans = self._spans(t.date())
        return self.rates[spans[bisect_right(spans, t.hour * 60 + t.minute, key=lambda s: s[0]) - 1][2]]

    def is_cheap(self, t: datetime) -> bool:
        """The day's lowest price, in a month that has dearer hours. A weekend at one low price counts too."""
        price = self.at(t).price
        month = [self.rates[k].price for weekend in (False, True) for _a, _b, k in self._tables[t.month, weekend]]
        return price < max(month) and price <= min(self.rates[k].price for _a, _b, k in self._spans(t.date()))

    def split(self, a: datetime, b: datetime) -> Iterator[tuple[Rate, float]]:
        """The rates between two moments, each with its share of the time."""
        total = (b - a).total_seconds()
        if total <= 0:
            yield self.at(b), 1.0
            return
        day = a.date()
        while (midnight := datetime.combine(day, time())) < b:
            for lo, hi, k in self._spans(day):
                part = (min(b, midnight + timedelta(minutes=hi)) - max(a, midnight + timedelta(minutes=lo))).total_seconds()
                if part > 0:
                    yield self.rates[k], part / total
            day += timedelta(days=1)

    def never_used(self) -> list[str]:
        """Rates that no hour of the year gets, because others above them cover it all."""
        used = {k for spans in self._tables.values() for _a, _b, k in spans}
        return [r.name for k, r in enumerate(self.rates[:-1]) if k not in used]

    def describe(self) -> str:
        """The whole plan in words (Markdown), to check against the utility's own page."""
        groups: list[tuple[list[int], list[Part], list[Part]]] = []
        for month in range(1, 13):
            week, end = self._parts(month, False), self._parts(month, True)
            same = next((g for g in groups if g[1] == week and g[2] == end), None)
            if same:
                same[0].append(month)
            else:
                groups.append(([month], week, end))
        out = []
        for months, week, end in groups:
            season = _month_range(months)
            for title, spans in ([("Every day", week)] if week == end else [("Weekdays", week), ("Weekends", end)]):
                out.append(f"**{title}{f', {season}' if season else ''}**\n" + "\n".join(self._lines(spans)))
        if self._holidays:
            names = ", ".join(HOLIDAY_NAMES[h] for h in HOLIDAYS if h in self._holidays)
            out.append(f"**Holidays that count as a weekend**\n- {names}"
                       + (f"\n- {OBSERVED_TEXT[self._observed]}" if OBSERVED_TEXT[self._observed] else ""))
        return "\n\n".join(out)

    def _parts(self, month: int, weekend: bool) -> list[Part]:
        """A day's rates, with the same rate entered twice in a row as one stretch."""
        out: list[Part] = []
        for a, b, k in self._tables[month, weekend]:
            if out and out[-1][2] == self.rates[k]:
                out[-1] = (out[-1][0], b, self.rates[k])
            else:
                out.append((a, b, self.rates[k]))
        return out

    @staticmethod
    def _lines(spans: Sequence[Part]) -> list[str]:
        parts = list(spans)
        if len(parts) > 1 and parts[0][2] == parts[-1][2]:
            # The night runs on past midnight
            parts = [*parts[1:-1], (parts[-1][0], parts[0][1], parts[0][2])]
        lines = []
        for a, b, r in parts:
            when = "All day" if len(parts) == 1 else f"{_clock(a)} to {_clock(b)}"
            lines.append(f"- {when}: {r.name}, {cents(r.price)}" + (f" (exports earn {cents(r.credit)})" if r.credit else ""))
        return lines


def _month_range(months: Sequence[int]) -> str:
    """"June to September", also across the new year; a list if there are holes; nothing for the whole year."""
    if len(months) == 12:
        return ""
    if len(months) == 1:
        return MONTH_NAMES[months[0] - 1]
    # A month whose predecessor is missing starts a stretch
    starts = [m for m in months if (m - 2) % 12 + 1 not in months]
    if len(starts) == 1:
        return f"{MONTH_NAMES[starts[0] - 1]} to {MONTH_NAMES[(starts[0] + len(months) - 2) % 12]}"
    return ", ".join(MONTH_NAMES[m - 1] for m in months)
