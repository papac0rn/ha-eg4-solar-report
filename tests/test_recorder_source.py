"""The Recorder data source: sensor matching, rebuilding the export's rows, and the diagnostics keys."""
from __future__ import annotations

import ast
import asyncio
import importlib
import sys
import types
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from conftest import PKG_DIR

analyzer = importlib.import_module("eg4sr.analyzer")
rs = importlib.import_module("eg4sr.recorder_source")

SERIAL = "1234A56789"
DAY = date(2026, 9, 26)
MIDNIGHT = datetime(2026, 9, 26)
INV = f"sensor.flexboss21_{SERIAL.lower()}_"
BANK = f"sensor.battery_bank_{SERIAL.lower()}_"

SETTINGS = {
    "array_names": ["South", "East"], "mppt_limits_a": [26, 26], "pv_max_v": 600, "output_ceiling_kw": 16,
    "pack_count": 4, "pack_discharge_a": 200, "cell_v_max": 3.65, "import_rate": 0.12, "export_credit": 0.05,
    "nominal_voltage": 240, "hv_watch": 0, "hv_act": 0, "utility_name": "the utility", "battery_kwh": 57.3,
    "known_issues": "",
}

# The real entity ids EG4 Web Monitor 3.5.1 creates for a FlexBOSS21 (serial changed)
REAL = {
    INV + "operating_state": None, INV + "pv1_voltage": "V", INV + "pv2_voltage": "V", INV + "pv1_power": "W",
    INV + "pv2_power": "W", INV + "battery_voltage": "V", INV + "battery_power": "W", INV + "state_of_charge": "%",
    INV + "grid_voltage": "V", INV + "grid_frequency": "Hz", INV + "ac_power": "W", INV + "output_power": "W",
    INV + "rectifier_power": "W", INV + "eps_power": "W", INV + "grid_export_power": "W",
    INV + "grid_import_power": "W", INV + "consumption_power": "W", INV + "yield": "kWh", INV + "charging": "kWh",
    INV + "discharging": "kWh", INV + "grid_export": "kWh", INV + "grid_import": "kWh",
    INV + "internal_temperature": "°C", INV + "radiator_1_temperature": "°C", INV + "radiator_2_temperature": "°C",
    INV + "fault_code": None, INV + "warning_code": None, INV + "cloud_status": None, INV + "battery_status": None,
    INV + "charging_lifetime": "kWh", INV + "grid_import_power_l1": "W",
    BANK + "battery_bank_min_soh": "%", BANK + "battery_bank_bms_discharge_current_limit": "A",
    BANK + "battery_bank_bms_charge_current_limit": "A", BANK + "battery_bank_min_cell_voltage": "V",
    BANK + "battery_bank_max_cell_voltage_delta": "V", BANK + "battery_bank_max_cell_temperature": "°C",
    BANK + "battery_bank_min_cell_temperature": "°C",
}


def _states(units: dict[str, str | None]) -> list[SimpleNamespace]:
    return [SimpleNamespace(entity_id=e, attributes={"unit_of_measurement": u} if u else {}) for e, u in units.items()]


def _at(hours: float) -> datetime:
    return MIDNIGHT + timedelta(hours=hours)


def _day_history() -> dict[str, list[tuple[datetime, str]]]:
    """A day as Recorder stores it: a point only when a value changes. 2 + 1 kW of PV from 8:00 to 16:00."""
    volts = [(MIDNIGHT + timedelta(minutes=2 * i), f"{244 + i % 5 / 10}") for i in range(720)]
    h: dict[str, list[tuple[datetime, str]]] = {
        INV + "grid_voltage": volts,
        INV + "pv1_power": [(MIDNIGHT, "0"), (_at(8), "2000"), (_at(16), "0")],
        INV + "pv2_power": [(MIDNIGHT, "0"), (_at(8), "1000"), (_at(16), "0")],
        INV + "pv1_voltage": [(MIDNIGHT, "0"), (_at(8), "380"), (_at(16), "0")],
        INV + "pv2_voltage": [(MIDNIGHT, "0"), (_at(8), "375"), (_at(16), "0")],
        INV + "ac_power": [(MIDNIGHT, "0"), (_at(8), "1500"), (_at(16), "0")],
        INV + "output_power": [(MIDNIGHT, "9000")],
        INV + "battery_power": [(MIDNIGHT, "-500"), (_at(8), "1500"), (_at(16), "0")],
        INV + "grid_import_power": [(MIDNIGHT, "1000")],
        INV + "grid_export_power": [(MIDNIGHT, "0")],
        INV + "consumption_power": [(MIDNIGHT, "1200")],
        INV + "state_of_charge": [(MIDNIGHT, "60"), (_at(10), "100")],
        INV + "operating_state": [(MIDNIGHT, "standby"), (_at(8), "pv_to_grid")],
        INV + "grid_frequency": [(MIDNIGHT, "60.0")],
        INV + "fault_code": [(MIDNIGHT, "0")],
        INV + "warning_code": [(MIDNIGHT, "0")],
        INV + "radiator_1_temperature": [(MIDNIGHT, "40")],
        INV + "radiator_2_temperature": [(MIDNIGHT, "35")],
        # Yesterday's totals are still showing at midnight and reset with the first poll
        INV + "yield": [(MIDNIGHT, "88.8"), (MIDNIGHT + timedelta(seconds=29), "0.0"), (_at(12), "12.0"), (_at(16), "24.0")],
        INV + "grid_import": [(MIDNIGHT, "50.9"), (MIDNIGHT + timedelta(seconds=29), "0.0"), (_at(23), "23.0")],
        INV + "grid_export": [(MIDNIGHT, "0.0")],
        INV + "charging": [(MIDNIGHT, "9.7"), (MIDNIGHT + timedelta(seconds=29), "0.0"), (_at(16), "12.0")],
        INV + "discharging": [(MIDNIGHT, "10.2"), (MIDNIGHT + timedelta(seconds=29), "0.0"), (_at(7), "4.0")],
        BANK + "battery_bank_min_soh": [(MIDNIGHT, "99")],
        BANK + "battery_bank_bms_discharge_current_limit": [(MIDNIGHT, "800.0")],
        BANK + "battery_bank_min_cell_voltage": [(MIDNIGHT, "3.300")],
        BANK + "battery_bank_max_cell_voltage_delta": [(MIDNIGHT, "0.020")],
        BANK + "battery_bank_max_cell_temperature": [(MIDNIGHT, "24.0")],
        BANK + "battery_bank_min_cell_temperature": [(MIDNIGHT, "22.0")],
    }
    return h


def _rows(history, start=DAY, end=DAY, **kw):
    return rs.build_rows(rs.discover_entities(_states(REAL), SERIAL), history, start, end, **kw)


def test_matches_the_real_entity_names():
    found = {c: m.entity_id for c, m in rs.discover_entities(_states(REAL), SERIAL).items()}
    assert found["pinv"] == INV + "ac_power"  # output_power is the house load
    assert found["Status"] == INV + "operating_state"  # not cloud_status or battery_status
    assert found["tradiator1"] == INV + "radiator_1_temperature"
    assert found["eToUserDay"] == INV + "grid_import"
    assert found["eChgDay"] == INV + "charging"
    assert found["SOH"] == BANK + "battery_bank_min_soh"
    assert found["maxDischgCurr"] == BANK + "battery_bank_bms_discharge_current_limit"


def test_other_inverters_and_domains_are_ignored():
    states = _states({"sensor.flexboss21_9999999999_pv1_power": "W", f"number.flexboss21_{SERIAL}_pv1_power": "W"})
    assert rs.discover_entities(states, SERIAL) == {}
    assert rs.discover_entities(_states(REAL), "") == {}


def test_units_and_missing_states():
    assert rs.normalize_value("ppv1", "1.5", "kW") == 1500
    assert rs.normalize_value("tradiator1", "104", "°F") == 40
    assert rs.normalize_value("MinCellVoltage", "3325", "mV") == 3.325
    assert rs.normalize_value("eToUserDay", "0.05", "MWh") == 50
    assert rs.normalize_value("warningCode", "16384") == 0x4000  # the sensor is decimal, the export is hex
    assert rs.normalize_value("Status", "pv_to_grid") == "pv_to_grid"
    for bad in (None, "", "unknown", "unavailable", "None"):
        assert rs.normalize_value("ppv1", bad, "W") is None


def test_unchanged_values_are_held_all_day():
    rows = _rows(_day_history())
    assert len(rows) == 288
    assert all(r["SOC(%)"] == 100 for r in rows if r["_t"] >= _at(10))
    assert all(r["warningCode"] == "0x0" and r["SOH"] == 99 for r in rows)


def test_yesterdays_totals_are_not_counted_today():
    rows = _rows(_day_history())
    for col, total in (("eDisChgDay", 4), ("eChgDay", 12), ("eToUserDay", 23), ("eToGridDay", 0)):
        assert max(r[col] for r in rows if col in r) == total, col
    # Before the first reset there is nothing to count yet
    early = _day_history()
    for name in ("yield", "grid_import", "charging", "discharging"):
        early[INV + name] = early[INV + name][:1]
    rows = _rows(early, now=MIDNIGHT + timedelta(minutes=12))
    assert not any(c in r for r in rows for c in ("eToUserDay", "eChgDay", "eDisChgDay"))


def test_pv_energy_per_array_adds_up_to_the_inverters_total():
    last = _rows(_day_history())[-1]
    assert (last["ePv1Day"], last["ePv2Day"]) == (16, 8)
    history = _day_history()
    history[INV + "yield"][-1] = (_at(16), "30.0")  # the inverter counted more than the samples add up to
    last = _rows(history)[-1]
    assert (last["ePv1Day"], last["ePv2Day"]) == (20, 10)


def test_charge_and_discharge_come_from_signed_battery_power():
    # Positive is charging: checked against 563 samples of a real FlexBOSS21 export
    rows = {r["_t"]: r for r in _rows(_day_history())}
    assert (rows[_at(2)]["pCharge"], rows[_at(2)]["pDisCharge"]) == (0, 500)
    assert (rows[_at(9)]["pCharge"], rows[_at(9)]["pDisCharge"]) == (1500, 0)


def test_short_warning_between_samples_is_kept():
    history = _day_history()
    t = _at(7) + timedelta(seconds=70)
    history[INV + "warning_code"] += [(t, "1048576"), (t + timedelta(seconds=90), "0")]
    rows = {r["_t"]: r for r in _rows(history)}
    assert rows[_at(7) + timedelta(minutes=5)]["warningCode"] == "0x100000"
    assert rows[_at(7) + timedelta(minutes=10)]["warningCode"] == "0x0"


def test_a_stretch_with_no_changes_at_all_is_a_gap():
    history = {e: [p for p in pts if not _at(2) < p[0] < _at(5)] for e, pts in _day_history().items()}
    rows = _rows(history)
    assert not any(_at(2.5) < r["_t"] < _at(5) for r in rows)
    report = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["data_gaps"]["status"] != "ok"
    assert checks["grid_outages"]["status"] == "ok"


def test_unavailable_grid_voltage_is_not_an_outage():
    history = _day_history()
    history[INV + "grid_voltage"] = [
        (t, "unavailable" if _at(3) <= t <= _at(3.5) else v) for t, v in history[INV + "grid_voltage"]
    ]
    report = analyzer.build_report_from_rows(_rows(history), SETTINGS, DAY, DAY)
    assert {c["id"]: c["status"] for c in report["checks"]}["grid_outages"] == "ok"


def test_off_grid_state_is_an_outage():
    history = _day_history()
    history[INV + "operating_state"] += [(_at(17), "off_grid_battery"), (_at(18), "standby")]
    history[INV + "grid_voltage"] = [
        (t, "0" if _at(17) <= t < _at(18) else v) for t, v in history[INV + "grid_voltage"]
    ]
    report = analyzer.build_report_from_rows(_rows(history), SETTINGS, DAY, DAY)
    assert {c["id"]: c["status"] for c in report["checks"]}["grid_outages"] != "ok"


def test_full_report_has_real_totals():
    report = analyzer.build_report_from_rows(_rows(_day_history()), SETTINGS, DAY, DAY)
    assert report["summary"].startswith("Good day. 24 kWh harvested")
    day = report["daily"][0]
    assert (day["pv"], day["import"], day["charge"], day["discharge"]) == (24, 23, 12, 4)
    assert day["load"] == pytest.approx(35, abs=0.2)  # 12 kWh from the inverter + 23 kWh bought
    status = {c["id"]: c["status"] for c in report["checks"]}
    assert [k for k, v in status.items() if v == "no_data"] == ["arrays_balance", "data_counter_crosscheck"]


def test_missing_key_sensors_stop_the_report_and_are_named():
    history = _day_history()
    del history[INV + "ac_power"], history[INV + "grid_import_power"]
    with pytest.raises(analyzer.AnalyzerError, match="AC power, Grid import power"):
        _rows(history)
    with pytest.raises(analyzer.AnalyzerError, match="no recorded"):
        _rows({})
    # Only the states carried in from before the range: nothing was recorded in it
    with pytest.raises(analyzer.AnalyzerError, match="no recorded"):
        _rows({e: pts[:1] for e, pts in _day_history().items()})
    with pytest.raises(analyzer.AnalyzerError):
        _rows(_day_history(), DAY, DAY - timedelta(days=1))


def test_off_grid_models_can_do_without_grid_sensors():
    states = [SimpleNamespace(entity_id=e, attributes={"unit_of_measurement": u}) for e, u in REAL.items()]
    found = rs.discover_entities(states, SERIAL)

    def off_grid_rows(*gone, limit=180, volts=None):
        history = _day_history()
        if volts is not None:
            history[INV + "grid_voltage"] = [(t, str(volts)) for t, _v in history[INV + "grid_voltage"]]
        for name in gone:
            del history[INV + name]
        return rs.build_rows(found, history, DAY, DAY, off_grid_volts=limit)

    # It can't sell, so a missing export sensor is no loss. A hybrid can, so there it still stops the report
    assert off_grid_rows("grid_export_power")
    with pytest.raises(analyzer.AnalyzerError, match="Grid export power"):
        off_grid_rows("grid_export_power", limit=None)
    # With a live grid, a missing import would make the house load too low
    with pytest.raises(analyzer.AnalyzerError, match="Grid import power"):
        off_grid_rows("grid_import_power")
    # A few stray volts are not a grid
    assert off_grid_rows("grid_import_power", volts=4.7)
    data = off_grid_rows("grid_voltage", "grid_import_power", "grid_export_power")
    for row in data:
        row.pop("eToUserDay", None)
    report = analyzer.build_report_from_rows(data, {**SETTINGS, "system_type": "12000XP"}, DAY, DAY)
    assert any(f["title"] == "Grid import wasn't recorded" for f in report["findings"])
    assert next(c for c in report["checks"] if c["id"] == "grid_outages")["status"] == "no_data"


def test_report_says_when_recorder_does_not_reach_back_far_enough():
    start = DAY - timedelta(days=6)
    report = analyzer.build_report_from_rows(_rows(_day_history(), start), SETTINGS, start, DAY)
    gap = next(c for c in report["checks"] if c["id"] == "data_gaps")
    assert (gap["status"], gap["result"]) == ("info", "Log starts Sep 26")


def test_no_pv_yet_today_is_not_missing_counters():
    row = {"vacr": "245", "SOC(%)": "60%", "ppv1": "0", "ePv1Day": "0", "ePv1All": "100.0"}
    rows = [{**row, "_t": MIDNIGHT + timedelta(minutes=5 * i)} for i in range(20)]
    report = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)
    assert next(c for c in report["checks"] if c["id"] == "data_counter_crosscheck")["status"] == "ok"


def test_missing_pv_counters_are_not_reported_as_zero_harvest():
    row = {"vacr": "245", "SOC(%)": "60%", "ppv1": "900"}
    rows = [{**row, "_t": MIDNIGHT + timedelta(minutes=5 * i)} for i in range(20)]
    summary = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)["summary"]
    assert "PV energy not logged" in summary and "0 kWh" not in summary


def test_fetch_reads_recorder_in_local_time(monkeypatch):
    tz = timezone(timedelta(hours=-4))
    asked = {}

    def get_significant_states(hass, begin, finish, ids, *flags):
        asked.update(begin=begin, finish=finish, ids=ids, flags=flags)
        return {
            e: [SimpleNamespace(last_updated=t.replace(tzinfo=tz).astimezone(timezone.utc), state=v) for t, v in pts]
            for e, pts in _day_history().items()
        }

    async def add_job(fn, *args):
        return fn(*args)

    recorder = types.ModuleType("homeassistant.components.recorder")
    recorder.get_instance = lambda hass: SimpleNamespace(async_add_executor_job=add_job)
    history = types.ModuleType("homeassistant.components.recorder.history")
    history.get_significant_states = get_significant_states
    dt = types.ModuleType("homeassistant.util.dt")
    dt.get_default_time_zone = lambda: tz
    dt.now = lambda: datetime(2026, 9, 28, 9, tzinfo=tz)
    dt.as_utc = lambda d: d.astimezone(timezone.utc)
    util = types.ModuleType("homeassistant.util")
    util.dt = dt
    for name, mod in {
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.components": types.ModuleType("homeassistant.components"),
        "homeassistant.components.recorder": recorder, "homeassistant.components.recorder.history": history,
        "homeassistant.util": util, "homeassistant.util.dt": dt,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    hass = SimpleNamespace(
        config=SimpleNamespace(components={"recorder"}), states=SimpleNamespace(async_all=lambda domain: _states(REAL))
    )
    rows = asyncio.run(rs.async_fetch_rows(hass, SERIAL, DAY, DAY))
    assert len(rows) == 288 and rows[0]["_t"] == MIDNIGHT
    assert asked["begin"] == datetime(2026, 9, 26, 4, tzinfo=timezone.utc)
    assert asked["finish"] - asked["begin"] == timedelta(days=1)
    hass.config.components = set()
    with pytest.raises(analyzer.AnalyzerError, match="Recorder isn't running"):
        asyncio.run(rs.async_fetch_rows(hass, SERIAL, DAY, DAY))


def test_partial_grid_protection_read_is_flagged():
    api = importlib.import_module("eg4sr.api")

    class Control:
        async def read_parameters(self, serial, start, count):
            if start == 127:
                raise TimeoutError
            return SimpleNamespace(parameters={})

    client = object.__new__(api.Eg4MonitorClient)
    client._client = SimpleNamespace(api=SimpleNamespace(control=Control()))
    asyncio.run(client.async_read_grid_protection(SERIAL))
    assert client.last_read_complete is False
    asyncio.run(client.async_read_grid_protection(SERIAL, ranges=((0, 127),)))
    assert client.last_read_complete is True
    assert "now if raw and self.client.last_read_complete" in (PKG_DIR / "coordinator.py").read_text(encoding="utf-8")


def test_diagnostics_redacts_every_private_field():
    tree = ast.parse((PKG_DIR / "diagnostics.py").read_text(encoding="utf-8"))
    value = next(n.value for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "TO_REDACT")
    assert {e.id for e in value.elts} >= {"CONF_USERNAME", "CONF_PASSWORD", "CONF_PLANT_ID", "CONF_PLANT_NAME",
                                          "CONF_INVERTERS", "CONF_UTILITY_NAME", "CONF_BASE_URL"}


def test_grid_charging_comes_from_the_rectifier_power():
    history = _day_history()
    history[INV + "rectifier_power"] = [(MIDNIGHT, "0"), (_at(1), "4000"), (_at(3), "0")]
    history[INV + "grid_import_power"] = [(MIDNIGHT, "1000"), (_at(1), "5000"), (_at(3), "1000")]
    history[INV + "grid_import"] = [(MIDNIGHT, "0.0"), (_at(3), "11.0"), (_at(23.9), "31.9")]
    rows = _rows(history)
    assert rows[-1]["eRecDay"] == pytest.approx(8, abs=0.1)
    day = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)["daily"][0]
    assert day["load"] == pytest.approx(12 + 31.9 - 8, abs=0.3)
