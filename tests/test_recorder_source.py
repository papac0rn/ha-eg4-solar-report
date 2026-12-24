"""Unit tests for the zero-cloud HA Recorder data source adapter and diagnostics redaction."""
from __future__ import annotations

import importlib
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

analyzer = importlib.import_module("eg4sr.analyzer")
const = importlib.import_module("eg4sr.const")
recorder_source = importlib.import_module("eg4sr.recorder_source")

DAY = date(2026, 9, 26)

SETTINGS = {
    "array_names": ["South", "East"],
    "mppt_limits_a": [26, 26],
    "pv_max_v": 600,
    "output_ceiling_kw": 16,
    "pack_count": 4,
    "pack_discharge_a": 200,
    "cell_v_max": 3.65,
    "import_rate": 0.12,
    "export_credit": 0.05,
    "nominal_voltage": 240,
    "hv_watch": 0,
    "hv_act": 0,
    "utility_name": "the utility",
    "battery_kwh": 57.3,
    "known_issues": "",
}


def _state(entity_id: str, unit: str | None = None) -> SimpleNamespace:
    attrs = {"unit_of_measurement": unit} if unit is not None else {}
    return SimpleNamespace(entity_id=entity_id, attributes=attrs)


def test_discover_entities_matches_serial_and_aliases():
    states = [
        _state("sensor.eg4_flexboss21_1234567890_pv1_power", "W"),
        _state("sensor.eg4_flexboss21_1234567890_pv_2_power", "kW"),
        _state("sensor.eg4_flexboss21_1234567890_grid_voltage", "V"),
        _state("sensor.eg4_flexboss21_1234567890_state_of_charge", "%"),
        _state("sensor.eg4_flexboss21_1234567890_radiator_1_temperature", "°F"),
        _state("sensor.eg4_flexboss21_1234567890_max_cell_voltage", "mV"),
        # Unrelated inverter serial & non-sensor domain must be ignored
        _state("sensor.eg4_flexboss21_9999999999_pv1_power", "W"),
        _state("number.eg4_flexboss21_1234567890_pv1_power", "W"),
    ]
    found = recorder_source.discover_entities(states, "1234567890")
    assert set(found) == {"ppv1", "ppv2", "vacr", "SOC(%)", "tradiator1", "MaxCellVoltage"}
    assert found["ppv1"].entity_id == "sensor.eg4_flexboss21_1234567890_pv1_power"
    assert found["ppv2"].unit == "kW"
    assert found["tradiator1"].unit == "°F"
    assert found["MaxCellVoltage"].unit == "mV"


def test_normalize_value_unit_conversions_and_invalid_states():
    assert recorder_source.normalize_value("ppv1", "1.5", "kW") == "1500"
    assert recorder_source.normalize_value("ppv1", "1500", "W") == "1500"
    assert recorder_source.normalize_value("tradiator1", "104", "°F") == "40"
    assert recorder_source.normalize_value("tradiator1", "40", "°C") == "40"
    assert recorder_source.normalize_value("MaxCellVoltage", "3325", "mV") == "3.325"
    assert recorder_source.normalize_value("SOC(%)", "82.5", "%") == "82.5%"
    assert recorder_source.normalize_value("SOH", "99", "%") == "99%"
    assert recorder_source.normalize_value("Status", "PV&Battery Grid on") == "PV&Battery Grid on"
    for bad in (None, "", "unknown", "unavailable", "None"):
        assert recorder_source.normalize_value("ppv1", bad, "W") is None
        assert recorder_source.normalize_value("Status", bad) is None


def test_resample_history_step_hold_and_staleness_gap():
    t0 = datetime(2026, 9, 26, 8, 0, 0)
    series = {
        "vacr": [
            (t0, "245.0"),
            (t0 + timedelta(minutes=12), "246.5"),
            # 2-hour gap -> buckets beyond 60 min staleness must be omitted
            (t0 + timedelta(hours=2, minutes=30), "244.0"),
        ],
    }
    rows = recorder_source.resample_history(
        series,
        DAY,
        DAY,
        interval_minutes=5,
        max_stale_minutes=60,
        now=t0 + timedelta(hours=3),
    )
    by_time = {r["_t"]: r for r in rows}
    assert by_time[t0]["vacr"] == "245.0"
    assert by_time[t0 + timedelta(minutes=10)]["vacr"] == "245.0"
    assert by_time[t0 + timedelta(minutes=15)]["vacr"] == "246.5"
    # At +1h10m (58 min after +12m), still within 60 min staleness
    assert (t0 + timedelta(minutes=70)) in by_time
    # At +1h15m (63 min after +12m), stale -> omitted so logger-gap detection sees the outage
    assert (t0 + timedelta(minutes=75)) not in by_time
    # Resumes at +2h30m
    assert by_time[t0 + timedelta(hours=2, minutes=30)]["vacr"] == "244.0"


def test_resample_history_raises_on_empty_or_bad_range():
    with pytest.raises(analyzer.AnalyzerError):
        recorder_source.resample_history({}, DAY, DAY)
    with pytest.raises(analyzer.AnalyzerError):
        recorder_source.resample_history({"vacr": [(datetime(2026, 9, 26, 8, 0), "240")]}, DAY, DAY - timedelta(days=1))


def test_recorder_rows_feed_build_report_from_rows_end_to_end():
    """End-to-end: Recorder-resampled partial telemetry produces a valid 22-check report."""
    series: dict[str, list[tuple[datetime, str]]] = {
        "Status": [],
        "vacr": [],
        "fac": [],
        "vpv1": [],
        "vpv2": [],
        "ppv1": [],
        "ppv2": [],
        "SOC(%)": [],
        "SOH": [],
        "vBat(V)": [],
        "pCharge": [],
        "pDisCharge": [],
        "pLoad": [],
        "pinv": [],
        "pToGrid": [],
        "pToUser": [],
        "tradiator1": [],
        "MaxCellVoltage": [],
        "MinCellVoltage": [],
        "MaxCellTemp": [],
        "MinCellTemp": [],
        "maxDischgCurr": [],
        "faultCode": [],
        "warningCode": [],
        # Deliberately omit ePv1Day / ePv2Day so counter cross-check degrades cleanly to no_data
    }
    base = datetime(2026, 9, 26, 0, 0, 0)
    for i in range(0, 288, 2):  # every 10 minutes across the full day
        t = base + timedelta(minutes=i * 5)
        hour = t.hour
        sunny = 8 <= hour <= 16
        series["Status"].append((t, "PV&Battery Grid on"))
        series["vacr"].append((t, "244.5"))
        series["fac"].append((t, "60.0"))
        series["vpv1"].append((t, "380" if sunny else "0"))
        series["vpv2"].append((t, "375" if sunny else "0"))
        series["ppv1"].append((t, "3200" if sunny else "0"))
        series["ppv2"].append((t, "3100" if sunny else "0"))
        series["SOC(%)"].append((t, "80%" if sunny else "55%"))
        series["SOH"].append((t, "99%"))
        series["vBat(V)"].append((t, "53.2"))
        series["pCharge"].append((t, "2000" if sunny else "0"))
        series["pDisCharge"].append((t, "0" if sunny else "1200"))
        series["pLoad"].append((t, "1500"))
        series["pinv"].append((t, "4300" if sunny else "1200"))
        series["pToGrid"].append((t, "2800" if sunny else "0"))
        series["pToUser"].append((t, "0"))
        series["tradiator1"].append((t, "42"))
        series["MaxCellVoltage"].append((t, "3.32"))
        series["MinCellVoltage"].append((t, "3.30"))
        series["MaxCellTemp"].append((t, "24"))
        series["MinCellTemp"].append((t, "22"))
        series["maxDischgCurr"].append((t, "800"))
        series["faultCode"].append((t, "0x0"))
        series["warningCode"].append((t, "0x0"))

    rows = recorder_source.resample_history(series, DAY, DAY, interval_minutes=5)
    assert len(rows) == 288

    report = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)
    assert report["samples"] == 288
    assert report["interval_min"] == 5.0
    assert len(report["checks"]) == 22
    by_id = {c["id"]: c for c in report["checks"]}
    assert by_id["grid_high_voltage"]["status"] == "ok"
    assert by_id["battery_soh"]["status"] == "ok"
    assert by_id["battery_cell_balance"]["status"] == "ok"
    assert by_id["data_gaps"]["status"] == "ok"
    # Missing daily PV energy counters degrade cleanly to no_data rather than crashing or false-green
    assert by_id["data_counter_crosscheck"]["status"] == "no_data"


def test_diagnostics_redaction_keys_cover_all_secrets():
    """Verify diagnostics.py declares both TO_REDACT and ISSUE_KEYS_TO_REDACT for all sensitive fields."""
    from pathlib import Path
    import ast

    src = Path(__file__).parent.parent / "custom_components" / "eg4_solar_report" / "diagnostics.py"
    tree = ast.parse(src.read_text())
    names = {
        node.targets[0].id
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    assert "TO_REDACT" in names
    assert "ISSUE_KEYS_TO_REDACT" in names
    text = src.read_text()
    for required in ("CONF_USERNAME", "CONF_PASSWORD", "CONF_PLANT_ID", "CONF_INVERTERS", "CONF_BASE_URL"):
        assert required in text
    assert "entry.runtime_data" in text
    assert "hass.data" not in text
