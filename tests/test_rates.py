"""Time-of-use rates: the schedule, the money in the report, and the setup pages.

The plans are modelled on published ones (Salt River Project, SCE, SMUD), with their prices rounded.
"""
from __future__ import annotations

import asyncio
import importlib
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from conftest import PKG_DIR
from test_analyzer import DAY as REAL_DAY
from test_analyzer import FIXTURES
from test_analyzer import SETTINGS as REAL_SETTINGS
from test_parallel import DAY, SETTINGS, A, B, build, rows

analyzer = importlib.import_module("eg4sr.analyzer")
rates = importlib.import_module("eg4sr.rates")


def window(name, price, start, end, days="all", **more):
    return {"name": name, "price": price, "start": f"{start}:00", "end": f"{end}:00", "days": days, **more}


NIGHT = window("Off-peak", 0.08, "23:00", "07:00")
SUMMER, WINTER = ["5", "6", "7", "8", "9", "10"], ["11", "12", "1", "2", "3", "4"]
# Peak on weekdays with different hours per season, two blocks in winter, and a cheap night all year
DESERT = [window("On-peak", 0.24, "14:00", "20:00", "weekdays", months=SUMMER),
          window("On-peak", 0.18, "05:00", "09:00", "weekdays", months=WINTER),
          window("On-peak", 0.18, "17:00", "21:00", "weekdays", months=WINTER),
          window("Super off-peak", 0.07, "23:00", "05:00")]
# A weekend price of its own, and a cheap day in the cold months
COAST = [window("On-peak", 0.59, "16:00", "21:00", "weekdays", months=["6", "7", "8", "9"]),
         window("Mid-peak", 0.44, "16:00", "21:00", "weekends", months=["6", "7", "8", "9"]),
         window("Mid-peak", 0.50, "16:00", "21:00", months=["10", "11", "12", "1", "2", "3", "4", "5"]),
         window("Super off-peak", 0.32, "08:00", "16:00", months=["10", "11", "12", "1", "2", "3", "4", "5"]),
         window("Off-peak", 0.33, "00:00", "00:00", months=["6", "7", "8", "9"])]


def at(prices, text):
    r = prices.at(datetime.fromisoformat(text))
    return r.name, r.price


def test_a_night_rate_runs_past_midnight():
    p = rates.Prices(0.2, 0.05, [NIGHT])
    assert [at(p, f"2026-12-22 {t}")[1] for t in ("00:00", "06:59", "07:00", "22:59", "23:00")] == [0.08, 0.08, 0.2, 0.2, 0.08]
    assert at(p, "2026-12-22 12:00")[0] == "Other hours"
    assert p.at(datetime(2026, 12, 22)).credit == 0.05  # not entered for the rate, so the plain credit


def test_seasons_and_weekdays():
    p = rates.Prices(0.12, 0.0345, DESERT)
    assert at(p, "2026-07-15 15:00") == ("On-peak", 0.24)  # a Wednesday
    assert at(p, "2026-07-18 15:00") == ("Other hours", 0.12)  # a Saturday
    assert at(p, "2026-10-30 14:30") == ("On-peak", 0.24)
    assert at(p, "2026-11-02 14:30") == ("Other hours", 0.12)
    assert at(p, "2026-01-14 05:00") == at(p, "2026-01-14 20:59") == ("On-peak", 0.18)
    assert at(p, "2026-01-14 04:59") == ("Super off-peak", 0.07)
    c = rates.Prices(0.36, 0, COAST)
    assert at(c, "2026-07-18 17:00") == ("Mid-peak", 0.44) and at(c, "2026-07-17 17:00") == ("On-peak", 0.59)
    assert at(c, "2026-07-17 03:00") == ("Off-peak", 0.33)  # the all-day rate at the bottom fills the rest
    assert at(c, "2026-02-03 08:00") == ("Super off-peak", 0.32) and at(c, "2026-02-03 22:00") == ("Other hours", 0.36)


def test_a_weekday_night_stops_at_midnight_on_friday():
    p = rates.Prices(0.2, 0, [window("Night", 0.08, "23:00", "07:00", "weekdays")])
    assert at(p, "2026-07-17 23:30")[0] == "Night" and at(p, "2026-07-18 01:00")[0] == "Other hours"
    assert at(p, "2026-07-19 23:30")[0] == "Other hours" and at(p, "2026-07-20 01:00")[0] == "Night"


def test_the_higher_rate_in_the_list_counts():
    car = window("Car", 0.05, "00:00", "06:00")
    assert at(rates.Prices(0.2, 0, [car, NIGHT]), "2026-07-15 01:00")[0] == "Car"
    hidden = rates.Prices(0.2, 0, [NIGHT, car])
    assert at(hidden, "2026-07-15 01:00")[0] == "Off-peak" and hidden.never_used() == ["Car"]
    assert rates.Prices(0.12, 0, DESERT).never_used() == rates.Prices(0.36, 0, COAST).never_used() == []


def test_holiday_dates():
    every = rates.holiday_dates(2027, rates.HOLIDAYS)
    assert every == {date(2027, *d) for d in (
        (1, 1), (1, 18), (2, 15), (3, 26), (5, 31), (6, 19), (7, 4), (9, 6), (10, 11), (11, 11), (11, 25), (11, 26),
        (12, 24), (12, 25))}
    assert rates.holiday_dates(2026, ["memorial", "good_friday"]) == {date(2026, 5, 25), date(2026, 4, 3)}
    # July 4 2027 is a Sunday, June 19 2027 a Saturday
    pair = ["independence", "juneteenth"]
    assert rates.holiday_dates(2027, pair, "sunday") == {date(2027, 7, 4), date(2027, 7, 5), date(2027, 6, 19)}
    assert date(2027, 6, 18) in rates.holiday_dates(2027, pair, "both")


def test_a_holiday_is_a_weekend_day():
    peak = [window("Peak", 0.5, "17:00", "20:00", "weekdays")]
    assert at(rates.Prices(0.2, 0, peak), "2026-12-25 18:00")[0] == "Peak"  # a Friday
    assert at(rates.Prices(0.2, 0, peak, ["christmas"]), "2026-12-25 18:00")[0] == "Other hours"
    # New Year's Day 2028 is a Saturday, observed in the year before
    p = rates.Prices(0.2, 0, peak, ["new_year"], "both")
    assert at(p, "2027-12-31 18:00")[0] == "Other hours" and at(p, "2027-12-30 18:00")[0] == "Peak"


def test_time_is_shared_out_over_the_rates_it_covers():
    p = rates.Prices(0.2, 0, [NIGHT])

    def shares(a, b):
        out = {}
        for r, share in p.split(datetime.fromisoformat(a), datetime.fromisoformat(b)):
            out[r.name] = out.get(r.name, 0) + share
        return out

    assert shares("2026-12-22 06:55", "2026-12-22 07:05") == {"Off-peak": 0.5, "Other hours": 0.5}
    assert shares("2026-12-21 22:00", "2026-12-22 08:00") == {"Off-peak": pytest.approx(0.8), "Other hours": pytest.approx(0.2)}
    assert shares("2026-12-22 07:00", "2026-12-22 07:00") == {"Other hours": 1.0}


def test_the_check_page_names_the_holidays_and_joins_a_split_night():
    split = [window("Night", 0.08, "23:00", "00:00"), window("Night", 0.08, "00:00", "07:00")]
    assert rates.Prices(0.2, 0, split, ["christmas", "labor"], "sunday").describe() == (
        "**Every day**\n- 7 AM to 11 PM: Other hours, 20¢\n- 11 PM to 7 AM: Night, 8¢\n\n"
        "**Holidays that count as a weekend**\n- Labor Day, Christmas Day\n"
        "- If one falls on a Sunday, the Monday after counts too.")
    # Two seasons with the same hours and price read as one
    twice = [window("Peak", 0.5, "17:00", "20:00", months=SUMMER), window("Peak", 0.5, "17:00", "20:00", months=WINTER)]
    assert rates.Prices(0.2, 0, twice).describe().count("**") == 2


def test_the_plan_in_words():
    assert rates.Prices(0.2, 0, [NIGHT]).describe() == (
        "**Every day**\n- 7 AM to 11 PM: Other hours, 20¢\n- 11 PM to 7 AM: Off-peak, 8¢")
    text = rates.Prices(0.12, 0.0345, DESERT).describe()
    assert "**Weekdays, November to April**\n- 5 AM to 9 AM: On-peak, 18¢ (exports earn 3.45¢)" in text
    assert "**Weekends, May to October**" in text and "2 PM to 8 PM: On-peak, 24¢" in text
    assert "midnight to 8 AM" not in rates.Prices(0.36, 0, COAST).describe()
    assert rates.Prices(0.2, 0, [window("Sunny", 0, "00:00", "12:30")]).describe().startswith(
        "**Every day**\n- midnight to 12:30 PM: Sunny, 0¢")


# The money


def tou(*windows, **more):
    return {"time_of_use": {"rates": list(windows), **more}}


def stat(report, label):
    return next(s for s in report["stats"] if s["label"] == label)


def real_report(**settings):
    content = (FIXTURES / "day-2026-09-26.xls").read_bytes()
    return analyzer.build_report({"anon": [content]}, {**REAL_SETTINGS, **settings}, REAL_DAY, REAL_DAY)


@pytest.mark.parametrize("make", [
    lambda **s: real_report(**s),
    lambda **s: build({A: rows()}, **s),
    lambda **s: build({A: rows(1.0), B: rows(0.5, shift_s=95)}, **s),
    lambda **s: build({A: rows(days=2), B: rows(0.5, skip=lambda t: 10 <= t.hour < 13, days=2)}, days=2, **s),
    lambda **s: build({A: rows(), B: rows(0.5)}, system_type="12000XP", **s),
    lambda **s: build({A: rows(eRecDay=3)}, **s),
])
def test_the_same_price_at_every_hour_gives_the_plain_report(make):
    flat = make()
    price, credit = (0.086, 0.049) if flat["range"]["start"] == "2026-09-26" and flat["array_names"][-1] == "West" else (0.12, 0.05)
    split = make(**tou(window("Night", price, "23:00", "07:00"), window("Day", price, "07:00", "23:00")))
    assert flat["rates"] is None
    totals, table = flat["totals"], split["rates"]
    for key in ("load", "import", "export"):
        assert table[key] == pytest.approx(totals[key], abs=0.15 * len(flat["daily"])), key
        assert sum(r[key] for r in table["rows"]) == pytest.approx(table[key], abs=0.15)
    assert table["cost"] == pytest.approx(totals["import"] * price, abs=0.02 * len(flat["daily"]))
    assert table["avoided"] == pytest.approx(max(totals["load"] - totals["import"], 0) * price, abs=0.04 * len(flat["daily"]))
    assert table["earned"] == pytest.approx(totals["export"] * credit, abs=0.02)
    assert stat(split, "Value") == stat(flat, "Value")
    assert {k: v for k, v in split["totals"].items()} == totals


def _day(edit, **settings):
    """One made-up day: `edit(hour, row)` sets the power in W, and the day counters follow from it."""
    counters = {"pToUser": "eToUserDay", "pToGrid": "eToGridDay", "pinv": "eInvDay", "prec": "eRecDay",
                "pCharge": "eChgDay", "pDisCharge": "eDisChgDay", "ppv1": "ePv1Day"}
    out, total = [], dict.fromkeys(counters.values(), 0.0)
    for n in range(288):
        t = datetime.combine(DAY, datetime.min.time()) + timedelta(minutes=5 * n)
        row = {"_t": t, "Status": "", "vacr": 240, "fac": 60, "SOC(%)": 60, **dict.fromkeys(counters, 0), "pLoad": 1000}
        out.append({**row, **{c: round(v, 1) for c, v in total.items()}})
        edit(n / 12, out[-1])
        for p, c in counters.items():
            total[c] += out[-1][p] / 12000
    return build({A: out}, **settings)


def _night_charging(hour, r):
    """12000XP: the battery fills from the grid at night and runs the house by day."""
    if hour < 7 or hour >= 23:
        r.update(pToUser=4000, pCharge=3000)
    else:
        r.update(pDisCharge=1000)


def test_cheap_power_stored_for_the_day_counts():
    r = _day(_night_charging, system_type="12000XP", import_rate=0.30, export_credit=0, **tou(NIGHT))
    rows_ = {x["name"]: x for x in r["rates"]["rows"]}
    assert rows_["Off-peak"]["import"] == pytest.approx(32, abs=0.4) and rows_["Off-peak"]["load"] == pytest.approx(8, abs=0.4)
    assert "Other hours" in rows_ and rows_["Other hours"]["import"] < 0.4 and rows_["Other hours"]["load"] == pytest.approx(16, abs=0.4)
    # 8 h at 8¢ and 16 h at 30¢ without the battery; 32 kWh at 8¢ with it
    assert r["rates"]["avoided"] == pytest.approx(8 * 0.08 + 16 * 0.30 - 32 * 0.08, abs=0.15)
    assert "on average" in stat(r, "Imported")["sub"]


def test_a_morning_report_says_why_the_value_is_below_zero():
    def edit(hour, r):
        if hour < 7:
            r.update(pToUser=9000, pCharge=8000)
    r = _day(edit, system_type="12000XP", import_rate=0.30, export_credit=0, **tou(NIGHT))
    # 16 daytime hours without any grid or battery counters moving count as nothing used
    assert r["rates"]["avoided"] < 0
    assert stat(r, "Value")["value"] == "≈ −$4" and "pays off when it is used" in stat(r, "Value")["sub"]


def test_exports_earn_what_that_hour_pays():
    def edit(hour, r):
        if 12 <= hour < 18:
            r.update(ppv1=4000, pinv=4000, pToGrid=3000)
    r = _day(edit, **tou(window("Evening", 0.4, "16:00", "21:00", credit=0.3), window("Free", 0.1, "12:00", "14:00", credit=0)))
    assert r["rates"]["earned"] == pytest.approx(6 * 0 + 6 * 0.05 + 6 * 0.3, abs=0.05)


def test_energy_from_a_logger_gap_is_shared_out_and_mentioned():
    def report(**s):
        return build({A: rows(skip=lambda t: 4 <= t.hour < 10)}, **s)
    r = report(**tou(NIGHT))["rates"]
    assert r["spread_kwh"] == pytest.approx(3.04, abs=0.1)
    night = next(x for x in r["rows"] if x["name"] == "Off-peak")
    assert night["import"] == pytest.approx(4, abs=0.1)  # 0.5 kW from 11 PM to 7 AM
    assert build({A: rows()}, **tou(NIGHT))["rates"]["spread_kwh"] == 0


def test_a_silent_inverter_does_not_move_energy_to_when_it_returns():
    r = build({A: rows(), B: rows(skip=lambda t: 5 <= t.hour < 12)}, **tou(NIGHT))["rates"]
    night = next(x for x in r["rows"] if x["name"] == "Off-peak")
    assert night["import"] == pytest.approx(8, abs=0.2)


def test_a_car_charged_at_the_cheapest_rate_is_fine():
    def car(start):
        def edit(hour, r):
            if start <= hour < start + 3:
                r.update(pToUser=11000, pLoad=11000)
        return next(c for c in _day(edit, soc_floor=20, battery_kwh=60, **tou(NIGHT))["checks"]
                    if c["id"] == "battery_grid_carrying_load")
    night, day = car(1), car(9)
    assert night["status"] == "ok" and "at the cheapest rate of the day" in night["result"] and "$2.6" in night["result"]
    assert day["status"] == "info" and "$3.9" in day["result"]


def _loads_check(edit, *windows, **settings):
    r = _day(edit, **{"soc_floor": 20, "battery_kwh": 60, **settings}, **tou(*windows))
    found = [f for f in r["findings"] if f["id"] == "battery_grid_carrying_load"]
    return next(c for c in r["checks"] if c["id"] == "battery_grid_carrying_load"), found


def test_a_cheap_car_charge_does_not_make_a_small_peak_load_a_finding():
    def edit(hour, r):
        if 1 <= hour < 4:
            r.update(pToUser=10000, pLoad=10000)
        elif 18 <= hour < 18.5:
            r.update(pToUser=1000, pLoad=10000, pDisCharge=9000)
    check, found = _loads_check(edit, NIGHT)
    assert check["status"] == "ok" and "all but 0.5 kWh at the cheapest rate" in check["result"] and not found


def test_only_the_dear_loads_are_counted_and_the_floor_is_checked():
    def edit(soc):
        def inner(hour, r):
            r["SOC(%)"] = soc
            if 1 <= hour < 4 or 18 <= hour < 19:
                r.update(pToUser=10000, pLoad=10000)
        return inner
    _check, (full,) = _loads_check(edit(80), NIGHT)
    assert full["detail"].startswith("1 load block(s)") and "10.0 kWh during them, not counting" in full["detail"]
    assert "up to 10 kWh above its floor" in full["action"] and "floor" not in full["detail"]
    _check, (empty,) = _loads_check(edit(21), NIGHT)
    assert "at or near its floor" in empty["detail"] and empty["action"] == "None."


def test_a_month_with_one_price_has_no_cheapest_rate():
    summer = rates.Prices(0.2, 0, [window("Peak", 0.5, "16:00", "21:00", "weekdays", months=SUMMER)])
    assert not summer.is_cheap(datetime(2026, 1, 14, 2)) and summer.is_cheap(datetime(2026, 7, 15, 2))
    assert summer.is_cheap(datetime(2026, 7, 18, 18)) and not summer.is_cheap(datetime(2026, 7, 15, 18))  # a Saturday
    assert not rates.Prices(0.2, 0).is_cheap(datetime(2026, 7, 15, 2))


def test_battery_losses_do_not_leave_a_rate_below_zero():
    def edit(hour, r):
        if hour < 5:
            r.update(pToUser=2000, prec=2800)
        elif 12 <= hour < 22:
            r.update(pToUser=1000, pinv=2000)
    r = _day(edit, **tou(NIGHT))
    table = r["rates"]
    assert {x["name"]: x["load"] for x in table["rows"]} == {"Other hours": pytest.approx(26, abs=0.1), "Off-peak": 0}
    assert table["load"] == r["totals"]["load"] and table["without"] == pytest.approx(26 * 0.12, abs=0.02)

    def off_grid(hour, r):
        if 0 <= hour < 4:
            r.update(ppv1=1000, pCharge=1250)
        elif hour >= 12:
            r.update(pToUser=1000)
    r = _day(off_grid, system_type="12000XP", **tou(NIGHT))
    assert min(x["load"] for x in r["rates"]["rows"]) >= 0
    assert sum(x["load"] for x in r["rates"]["rows"]) == pytest.approx(r["totals"]["load"], abs=0.15)


@pytest.mark.parametrize("other", [
    lambda t, x: x,  # both off grid
    lambda t, x: {**x, "Status": "Normal"},  # only one says so
    lambda t, x: None if 10 <= t.hour < 12 else x,  # one silent for a while
])
@pytest.mark.parametrize("status", ["Normal", "Off-Grid"])
def test_backup_output_counts_the_same_as_in_the_daily_table(status, other):
    def backup(change):
        out = []
        for x in rows():
            t = x["_t"]
            x = {**x, "eEpsDay": round((t.hour + t.minute / 60) * 0.5, 2), "Status": status if 9 <= t.hour < 14 else "Normal"}
            if (x := change(t, x)) is not None:
                out.append(x)
        return out
    r = build({A: backup(lambda t, x: x), B: backup(other)}, **tou(NIGHT))
    assert r["rates"]["load"] == pytest.approx(r["totals"]["load"], abs=0.1)


@pytest.mark.parametrize(("avoided", "earned", "value", "sub"), [
    (20, 11, "≈ $31", "$20 avoided + $11 export credit"),
    (-0.3, 0, "≈ $0", "$0 avoided + $0 export credit"),
    (-3, 12, "≈ $9", "$12 export credit − $3 for grid power that went into the battery"),
    (-4, 0, "≈ −$4", "grid power bought for the battery pays off when it is used"),
])
def test_the_value_tile_explains_its_number(avoided, earned, value, sub):
    ctx = analyzer._build_ctx(analyzer.Log(rows()), SETTINGS, DAY, DAY)
    tiles = analyzer._stats(ctx, {"cost": 1, "import": 10, "avoided": avoided, "earned": earned})
    tile = next(x for x in tiles if x["label"] == "Value")
    assert (tile["value"], tile["sub"]) == (value, sub)


def test_clipped_solar_is_worth_what_that_hour_pays():
    ctx = analyzer._build_ctx(
        analyzer.Log(rows(pinv=11800)[140:160]),
        {**SETTINGS, **tou(window("Noon", 0.1, "11:00", "14:00", credit=0.2))}, DAY, DAY)
    assert "20.0¢ is roughly $0.10" in analyzer.rule_inverter_output_ceiling(ctx).action


# The pages


@pytest.fixture
def flow_mod():
    pytest.importorskip("homeassistant")
    try:
        return importlib.import_module("eg4sr.config_flow")
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")


def _run(coro):
    return asyncio.run(coro)


def _plain(flow):
    flow.async_show_form = flow.async_show_menu = lambda **kw: kw
    flow.async_create_entry = lambda **kw: kw
    return flow


GRID = {"import_rate": 0.2, "export_credit": 0.03}


def test_setup_asks_for_the_rates_only_when_wanted(flow_mod, monkeypatch):
    monkeypatch.setattr(flow_mod, "_location_selector", lambda _hass: str)
    flow = _plain(flow_mod.Eg4SolarReportConfigFlow())
    flow.hass = None
    assert _run(flow.async_step_grid({**GRID, "time_of_use": False}))["step_id"] == "location"
    page = _run(flow.async_step_grid({**GRID, "time_of_use": True}))
    assert page["step_id"] == "tou" and page["description_placeholders"]["price"] == "20¢"
    page["data_schema"]({"tou_rates": [NIGHT], "tou_observed": "none"})  # Home Assistant accepts what the page sends
    check = _run(flow.async_step_tou({"tou_rates": [NIGHT], "tou_observed": "none"}))
    assert check["step_id"] == "tou_check" and "11 PM to 7 AM: Off-peak, 8¢" in check["description_placeholders"]["plan"]
    again = _run(flow.async_step_tou())
    assert again["data_schema"].schema and next(iter(again["data_schema"].schema)).description["suggested_value"] == [NIGHT]
    assert _run(flow.async_step_tou_done())["step_id"] == "location"
    assert flow._data["tou_rates"] == [NIGHT] and flow._data["tou_holidays"] == []


def test_wrong_rates_are_explained(flow_mod):
    flow = _plain(flow_mod.Eg4SolarReportConfigFlow())
    flow._data = dict(GRID)

    def error(*listed):
        page = _run(flow.async_step_tou({"tou_rates": list(listed), "tou_observed": "none"}))
        return page.get("errors", {}).get("tou_rates"), page["description_placeholders"].get("unused")

    assert error({**NIGHT, "price": 8}) == ("price_in_cents", "")
    assert error({**NIGHT, "credit": 8}) == ("price_in_cents", "")
    assert error({**NIGHT, "name": " "}) == error({"name": "x"}) == ("rate_incomplete", "")
    assert error(NIGHT, window("Car", 0.05, "00:00", "06:00")) == ("rate_never_used", "Car")
    for bad in ({"price": ""}, {"price": "abc"}, {"price": float("nan")}, {"start": "x"}, {"end": None}):
        assert error({**NIGHT, **bad}) == ("rate_incomplete", ""), bad
    assert error({**NIGHT, "price": -0.05}) == error({**NIGHT, "credit": -1}) == ("price_below_zero", "")
    assert "tou_rates" not in flow._data
    # An emptied export price is no export price
    assert error({**NIGHT, "credit": ""}) == (None, None)
    assert flow._prices(flow._data).at(datetime(2026, 12, 22)).credit == GRID["export_credit"]


def test_configure_changes_only_the_prices(flow_mod, monkeypatch):
    entry = NS(data={**GRID, "inverters": ["1"]}, options={"pack_count": 4, "tou_rates": [NIGHT]})
    monkeypatch.setattr(flow_mod.Eg4SolarReportOptionsFlow, "config_entry", entry, raising=False)
    flow = _plain(flow_mod.Eg4SolarReportOptionsFlow())
    assert _run(flow.async_step_init())["menu_options"] == ["settings", "prices"]
    assert _run(flow.async_step_prices())["data_schema"]({}) == {**GRID, "time_of_use": False}
    saved = _run(flow.async_step_prices({"import_rate": 0.25, "export_credit": 0, "time_of_use": False}))["data"]
    assert saved == {"pack_count": 4, "tou_rates": [NIGHT], "import_rate": 0.25, "export_credit": 0, "time_of_use": False}
    assert _run(flow.async_step_prices({**GRID, "time_of_use": True}))["step_id"] == "tou"
    _run(flow.async_step_tou({"tou_rates": [NIGHT], "tou_holidays": ["christmas"], "tou_observed": "sunday"}))
    saved = _run(flow.async_step_tou_done())["data"]
    assert saved["time_of_use"] and saved["tou_holidays"] == ["christmas"] and saved["pack_count"] == 4
    # An emptied list means one price again
    _run(flow.async_step_prices({**GRID, "time_of_use": True}))
    saved = _run(flow.async_step_tou({"tou_observed": "none"}))["data"]
    assert saved["time_of_use"] is False and saved["tou_rates"] == []


def test_every_choice_has_a_text(flow_mod):
    texts = json.loads((PKG_DIR / "strings.json").read_text(encoding="utf-8"))["selector"]
    assert texts["tou_holiday"]["options"] == rates.HOLIDAY_NAMES
    assert set(texts["tou_observed"]["options"]) == set(rates.OBSERVED_CHOICES)
    assert set(texts["tou_rate"]["fields"]) == set(flow_mod._rate_list().config["fields"])
    assert set(rates.HOLIDAYS) == {*rates.FIXED_HOLIDAYS, *rates.FLOATING_HOLIDAYS, "good_friday", "day_after_thanksgiving"}
