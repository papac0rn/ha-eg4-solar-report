"""Off-grid running: always on a 12000XP or 6000XP, and in an outage or by choice on any other model."""
from __future__ import annotations

import asyncio
import importlib
from datetime import date, datetime, timedelta

import pytest

from test_parallel import SETTINGS, _import

analyzer = importlib.import_module("eg4sr.analyzer")
const = importlib.import_module("eg4sr.const")
parallel = importlib.import_module("eg4sr.parallel")

DAY = date(2026, 9, 26)
XP = {**SETTINGS, "system_type": "12000XP", "mppt_limits_a": [35, 35], "pv_max_v": 480, "output_ceiling_kw": 12}


def rows(vacr=244, fac=60) -> list[dict]:
    """A steady 2 kW house: grid until 06:00 (also charging the battery at 1 kW), then sun and battery."""
    out, kwh = [], dict.fromkeys(("ePv1Day", "ePv2Day", "eToUserDay", "eChgDay", "eDisChgDay"), 0.0)
    for n in range(288):
        t = datetime.combine(DAY, datetime.min.time()) + timedelta(minutes=5 * n)
        night = n < 72 and bool(vacr)
        solar = 3000 if 108 <= n < 204 else 0
        charge = 1000 if night or solar else 0
        discharge = 0 if night or solar else 2000
        bought = 3000 if night else 0
        for col, watts in (("ePv1Day", solar * 0.6), ("ePv2Day", solar * 0.4), ("eToUserDay", bought),
                           ("eChgDay", charge), ("eDisChgDay", discharge)):
            kwh[col] += watts / 12000
        out.append({
            "_t": t, "Status": "AC Charge" if night else "PV+Battery Off Grid", "vacr": vacr, "fac": fac,
            "SOC(%)": 60, "SOH": 99, "ppv1": solar * 0.6, "ppv2": solar * 0.4, "vpv1": 330, "vpv2": 330, "vBat(V)": 53,
            "pinv": 0, "prec": charge if night else 0, "peps": 0 if night else 2000, "pToGrid": 0, "pToUser": bought,
            "pCharge": charge, "pDisCharge": discharge, "pLoad": 0, "eInvDay": 0, "eToGridDay": 0, **kwh,
            "eEpsDay": 0, "tinner": 30, "tradiator1": 40, "tradiator2": 38, "MaxCellTemp": 20, "MinCellTemp": 18,
            "MaxCellVoltage": 3.32, "MinCellVoltage": 3.31, "maxChgCurr": 800, "maxDischgCurr": 800,
            "faultCode": "0x0", "warningCode": "0x0",
        })
    return out


def statuses(report):
    return {c["id"]: c["status"] for c in report["checks"]}


def test_load_and_grid_are_right_on_an_off_grid_inverter():
    report = analyzer.build_report_from_rows(rows(), XP, DAY, DAY)
    day = report["daily"][0]
    assert day["load"] == pytest.approx(48, abs=0.2)
    assert day["import"] == pytest.approx(18, abs=0.1) and day["pv"] == pytest.approx(24, abs=0.1)
    # "Off grid" is how it normally runs, not an outage
    assert statuses(report)["grid_outages"] == "ok"
    assert statuses(report)["inverter_output_ceiling"] == "ok"


def test_charging_from_the_grid_is_not_house_load():
    log = analyzer.with_backup_output(analyzer.Log(rows()), XP)
    assert {round(v) for v in log.f("pLoad")} == {2000}
    assert max(log.f("pinv")) == 2000


def hybrid(vacr=0, off_from=144, off_to=288) -> list[dict]:
    """A FlexBOSS with a steady 2 kW house, off grid for part of the day: the normal output stops and the load is blank."""
    out, normal, backup = [], 0.0, 0.0
    for n, row in enumerate(rows(vacr=244)):
        off = off_from <= n < off_to
        normal, backup = normal + (0 if off else 2 / 12), backup + (2 / 12 if off else 0)
        row.update({
            "Status": "PV&Battery Grid off" if off else "Battery Grid on", "vacr": vacr if off else 244,
            "fac": (60 if vacr else 0) if off else 60, "pinv": 0 if off else 2000, "peps": 2000 if off else 0,
            "pLoad": "" if off else 2000, "prec": 0, "pToUser": 0, "eToUserDay": 0, "eInvDay": normal, "eEpsDay": backup,
        })
        out.append(row)
    return out


HYBRIDS = ["FlexBOSS21", "FlexBOSS18", "18kPV", "Other"]


@pytest.mark.parametrize("model", HYBRIDS)
def test_a_hybrid_counts_the_house_in_an_outage(model):
    report = analyzer.build_report_from_rows(hybrid(), {**XP, "system_type": model}, DAY, DAY)
    assert report["daily"][0]["load"] == pytest.approx(48, abs=0.3)
    assert statuses(report)["grid_outages"] == "watch"


@pytest.mark.parametrize("model", HYBRIDS)
def test_off_grid_by_choice_is_not_an_outage(model):
    report = analyzer.build_report_from_rows(hybrid(vacr=244), {**XP, "system_type": model}, DAY, DAY)
    assert report["daily"][0]["load"] == pytest.approx(48, abs=0.3)
    assert statuses(report)["grid_outages"] == "ok"


def test_a_short_off_grid_spell_is_still_a_blip():
    data = hybrid(vacr=244, off_from=150, off_to=152)
    assert statuses(analyzer.build_report_from_rows(data, SETTINGS, DAY, DAY))["grid_outages"] == "watch"


def test_a_hybrid_that_never_has_a_grid():
    report = analyzer.build_report_from_rows(hybrid(off_from=0), {**SETTINGS, "soc_floor": 60}, DAY, DAY)
    assert statuses(report)["grid_outages"] == "info" and statuses(report)["grid_low_voltage"] == "no_data"
    assert report["daily"][0]["load"] == pytest.approx(48, abs=0.3) and report["daily"][0]["self_pct"] == 100
    # The on-grid floor has no meaning here
    assert not any("floor" in f["title"].lower() for f in report["findings"])


def test_an_outage_that_also_stopped_the_log_is_counted():
    data = hybrid(off_from=100, off_to=150)
    kept = data[:99] + data[152:]
    report = analyzer.build_report_from_rows(kept, SETTINGS, DAY, DAY)
    assert report["daily"][0]["load"] == pytest.approx(48, abs=0.5)


def test_two_hybrids_in_an_outage():
    report = parallel.build_report({"0000AA1111": hybrid(), "0000BB2222": hybrid()}, SETTINGS, DAY, DAY)
    assert report["daily"][0]["load"] == pytest.approx(96, abs=0.5)
    assert statuses(report)["grid_outages"] == "watch"


def test_filling_the_battery_from_the_grid_never_shows_negative_figures():
    data = [r for r in rows() if r["_t"].hour < 5]
    report = analyzer.build_report_from_rows(data, XP, DAY, DAY)
    assert report["daily"][0]["self_pct"] == 0 and report["totals"]["self_pct"] == 0
    assert "-" not in report["summary"].split("self-supplied")[0]


def test_a_real_outage_is_still_found():
    data = rows()
    for row in data[150:160]:
        row["vacr"], row["fac"] = 0, 0
    assert statuses(analyzer.build_report_from_rows(data, XP, DAY, DAY))["grid_outages"] == "watch"


def test_no_utility_connection_is_not_an_outage():
    report = analyzer.build_report_from_rows(rows(vacr=0, fac=0), XP, DAY, DAY)
    seen = statuses(report)
    assert seen["grid_outages"] == "info" and seen["grid_low_voltage"] == seen["grid_frequency"] == "no_data"
    assert any(f["title"] == "No grid power in this period" for f in report["findings"])
    assert report["daily"][0]["load"] == pytest.approx(48, abs=0.2)


def test_two_12000xp_in_parallel():
    report = parallel.build_report({"0000AA1111": rows(), "0000BB2222": rows()}, XP, DAY, DAY)
    assert report["daily"][0]["load"] == pytest.approx(96, abs=0.4)
    assert statuses(report)["grid_outages"] == "ok"
    combined = parallel.combine_rows([analyzer.with_backup_output(analyzer.Log(rows()), XP)] * 2, True, True)
    assert {round(r["pLoad"]) for r in combined} == {4000}


@pytest.mark.parametrize(("name", "expected"), [
    ("12000XP", "12000XP"), ("SNA-US 12K", "12000XP"), ("SNA-US 15K", "12000XP"), ("EG4-12KXP", "12000XP"),
    ("EG4-15KXP", "12000XP"), ("EG4-6KXP", "6000XP"), ("FlexBOSS21", "FlexBOSS21"), ("FlexBOSS18", "FlexBOSS18"),
    ("18KPV", "18kPV"), ("Something new", "Other"),
])
def test_setup_picks_the_model(name, expected):
    assert _import("eg4sr.config_flow")._guess_system_type(name) == expected


def test_limits_match_the_spec_sheets():
    assert const.SYSTEM_PROFILES["FlexBOSS21"] == {"mppt_limits_a": "26,26,15", "pv_max_v": 600, "output_ceiling_kw": 16}
    assert const.SYSTEM_PROFILES["FlexBOSS18"] == {"mppt_limits_a": "26,26", "pv_max_v": 600, "output_ceiling_kw": 13}
    assert const.SYSTEM_PROFILES["12000XP"] == {"mppt_limits_a": "35,35", "pv_max_v": 480, "output_ceiling_kw": 12}


@pytest.mark.parametrize("model", const.SYSTEM_TYPES)
def test_the_prefilled_arrays_screen_can_be_submitted(model):
    flow = _import("eg4sr.config_flow").Eg4SolarReportConfigFlow()
    flow._data = {"system_type": model}
    flow.async_show_form = lambda **kw: kw
    form = asyncio.run(flow.async_step_arrays())
    values = {str(k): (k.description or {}).get("suggested_value") if k.description else k.default()
              for k in form["data_schema"].schema}
    assert asyncio.run(flow.async_step_arrays(values))["step_id"] == "grid"
