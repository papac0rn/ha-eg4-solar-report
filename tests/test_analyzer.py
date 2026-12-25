"""Analyzer tests (loaded through conftest's eg4sr package, so Home Assistant isn't needed).

The day fixture is a real Monitor Center export with the serial removed. The expected values come from the
prototype's published review of that same day.
"""
from __future__ import annotations

import importlib
from datetime import date, datetime
from pathlib import Path

import pytest

analyzer = importlib.import_module("eg4sr.analyzer")
charts = importlib.import_module("eg4sr.charts")

Check = analyzer.Check
FIXTURES = Path(__file__).parent / "fixtures"
DAY = date(2026, 9, 26)

SETTINGS = {
    "array_names": ["South", "East", "West"],
    "mppt_limits_a": [26, 26, 15],
    "pv_max_v": 600,
    "output_ceiling_kw": 16,
    "pack_count": 4,
    "pack_discharge_a": 200,
    "cell_v_max": 3.65,
    "import_rate": 0.086,
    "export_credit": 0.049,
    "nominal_voltage": 240,
    "hv_watch": 0,  # automatic
    "hv_act": 0,
    "utility_name": "the utility",
    "battery_kwh": 0,
    "known_issues": "",
}


@pytest.fixture(scope="module")
def day_report() -> dict:
    content = (FIXTURES / "day-2026-09-26.xls").read_bytes()
    return analyzer.build_report({"anon": [content]}, SETTINGS, DAY, DAY)


def _check(report: dict, check_id: str) -> dict:
    return next(c for c in report["checks"] if c["id"] == check_id)


def _finding(report: dict, check_id: str) -> dict:
    return next(f for f in report["findings"] if f["id"] == check_id)


def test_catalog_has_22_unique_checks():
    ids = [rid for rid, _group, _name in analyzer.RULE_CATALOG]
    assert len(ids) == len(set(ids)) == 22
    assert [r.__name__.removeprefix("rule_") for r in analyzer.RULES] == ids


def test_verdict_uses_worst_severity():
    assert analyzer.verdict_for([]) == "healthy"
    assert analyzer.verdict_for([Check("grid_outages", "ok", "x"), Check("data_gaps", "info", "y")]) == "healthy"
    assert analyzer.verdict_for([Check("grid_high_voltage", "watch", "x")]) == "watch"
    assert analyzer.verdict_for([Check("grid_high_voltage", "watch", "x"), Check("inverter_faults", "act", "y")]) == "act"


def test_known_issues_downgrade_to_info():
    checks = [Check("grid_high_voltage", "act", "Peak 266 V"), Check("data_gaps", "watch", "1 gap")]
    analyzer.apply_known_issues(checks, {"grid_high_voltage"})
    assert checks[0].severity == "info"
    assert checks[1].severity == "watch"


def test_parse_values():
    assert analyzer._num("70%") == 70
    assert analyzer._num("") is None
    assert analyzer._code("0x2F04") == 0x2F04
    assert analyzer._bits(1 << 4 | 1 << 27) == [4, 27]


def test_day_shape(day_report):
    assert day_report["samples"] == 260
    assert day_report["interval_min"] == 4.0
    assert len(day_report["checks"]) == 22
    assert sum(day_report["counts"].values()) == 22
    assert len(day_report["stats"]) == 15
    assert "_chart_series" in day_report


def test_day_pv_matches_answer_key(day_report):
    row = day_report["daily"][0]
    assert row["pv"] == pytest.approx(116.6, abs=0.05)
    assert row["arrays"] == [60.3, 29.4, 26.9]


def test_day_grid_voltage_matches_answer_key(day_report):
    check = analyzer.rule_grid_high_voltage(_day_ctx())
    facts = dict(check.facts)
    assert facts["Peak"] == "259.9 V at Sep 26 14:46"
    assert facts["Peak export"] == "14.4 kW at 13:58"
    assert float(facts["V vs export"].split("=")[1]) == pytest.approx(0.96, abs=0.01)
    assert "Time > 254 V (ANSI service limit)" in facts
    # Rev D: judged against the 264 V trip, so the day is ok and the margin is shown
    assert check.severity == "ok"
    assert check.result == "Peak 259.9 V · 4.1 V below the 264 V trip (assumed)"
    assert "Volt-watt curtailment" in check.detail
    assert _check(day_report, "grid_high_voltage")["status"] == "ok"
    assert not any(f["id"] == "grid_high_voltage" for f in day_report["findings"])


def test_day_clean_inverter_and_battery(day_report):
    for check_id in ("inverter_faults", "inverter_warnings", "grid_outages", "battery_packs_online",
                     "battery_pack_dropout", "battery_soh", "data_gaps", "data_counter_crosscheck"):
        assert _check(day_report, check_id)["status"] == "ok", check_id
    assert "800 A" in _check(day_report, "battery_packs_online")["result"]
    assert _check(day_report, "battery_soh")["result"] == "SOH 99%"
    assert _check(day_report, "grid_low_voltage")["result"] == "Low of 245.6 V"


def test_day_cell_spread_matches_answer_key(day_report):
    result = _check(day_report, "battery_cell_balance")["result"]
    typical = int(result.split("Spread ")[1].split(" mV")[0])
    assert 12 <= typical <= 17
    assert "44 mV peak" in result


def test_day_heatsink_gap_is_a_fact_not_a_finding(day_report):
    check = analyzer.rule_inverter_heatsink(_day_ctx())
    facts = dict(check.facts)
    assert facts["Heatsink 1"] == "peak 73 °C at 12:13"
    gap_text = facts["Heatsink 1 vs others, overnight"]
    assert gap_text.endswith("(normal: heatsink 1 carries battery current)")
    assert float(gap_text.split(" °C")[0]) == pytest.approx(3.3, abs=0.3)
    assert check.severity == "ok"
    assert not any(f["id"] == "inverter_heatsink" for f in day_report["findings"])


def test_charts_render_from_the_day(day_report):
    rendered = charts.render_all(day_report["_chart_series"], SETTINGS)
    for name, data in rendered.items():
        assert b"No data" not in data, name


def test_downsampled_series_is_small(day_report):
    assert len(day_report["series"]["t"]) <= analyzer.MAX_ATTR_POINTS


def test_empty_range_raises():
    content = (FIXTURES / "day-2026-09-26.xls").read_bytes()
    with pytest.raises(analyzer.AnalyzerError):
        analyzer.build_report({"anon": [content]}, SETTINGS, date(2026, 9, 27), date(2026, 9, 27))


@pytest.fixture(scope="module")
def dropout_report() -> dict:
    content = (FIXTURES / "pack-dropout-2026-08-24_27.xls").read_bytes()
    return analyzer.build_report({"anon": [content]}, SETTINGS, date(2026, 8, 24), date(2026, 8, 27))


def test_pack_dropout_is_caught_and_recovery_found(dropout_report):
    """August: one of four packs was offline (600 A limit) until it rejoined at 12:53 on Aug 26."""
    f = _finding(dropout_report, "battery_packs_online")
    assert f["severity"] == "act"
    assert f["title"] == "Battery pack offline: 3 of 4 packs"
    assert "until Aug 26 12:49" in f["detail"]
    assert "SOC stepped from 95% to 88%" in f["detail"]
    assert dropout_report["verdict"] == "act"


def test_multi_day_table(dropout_report):
    days = [d["day"] for d in dropout_report["daily"]]
    assert days == ["Aug 24", "Aug 25", "Aug 26", "Aug 27"]
    assert dropout_report["daily"][0]["pv"] == pytest.approx(135.7, abs=0.05)
    assert dropout_report["totals"]["pv"] == pytest.approx(135.7 + 139.1 + 97.4 + 121.7, abs=0.2)
    assert _check(dropout_report, "data_counter_crosscheck")["status"] == "ok"

def _ctx_with_codes(warnings: dict[int, int]) -> object:
    """The real day with warning codes injected at sample indexes."""
    _header, rows = analyzer.parse_export((FIXTURES / "day-2026-09-26.xls").read_bytes())
    for i, code in warnings.items():
        rows[i]["warningCode"] = f"0x{code:X}"
    log = analyzer.Log(rows)
    return analyzer._build_ctx(log, SETTINGS, DAY, DAY)


def test_code_judgement_transient_persistent_unknown():
    ctx = _ctx_with_codes({
        100: 1 << 17,                                  # W017 once, 1 sample: transient
        **{i: 1 << 27 for i in range(150, 160)},        # W027 for 40 min: persistent
        200: 1 << 19,                                   # bit 19 is not in the table
    })
    occ = {o["code"]: o for o in analyzer.code_occurrences(ctx, "warning")}
    assert occ["W017"]["classification"] == "transient"
    assert occ["W017"]["verdict"] in ("ok", "info")
    assert occ["W027"]["classification"] == "persistent"
    assert occ["W027"]["verdict"] == "act"
    assert occ["W027"]["name"] == "Battery open circuit"
    assert occ["W019"]["verdict"] == "watch"
    assert occ["W019"]["name"].startswith("Unknown code W019")


def test_transient_with_voltage_excursion_is_ok():
    # Sample near the 14:46 peak (259.9 V is within 2 V of nothing, so use a low hv_act to make it an excursion)
    ctx = _ctx_with_codes({200: 1 << 17})
    ctx.hv_act = 255
    occ = analyzer.code_occurrences(ctx, "warning")
    assert occ[0]["verdict"] == "ok"
    assert "cleared on its own" in occ[0]["why"]


def test_panels(day_report):
    temps = {t["sensor"]: t for t in day_report["temperatures"]}
    assert temps["Heatsink 1"]["max"] == 73
    assert temps["Heatsink 1"]["status"] == "ok"
    assert "normal: heatsink 1 carries battery current" in temps["Heatsink 1"]["note"]
    alarms = {a["alarm"].split(" (")[0]: a for a in day_report["alarms"]}
    assert alarms["Fault codes"]["count"] == 0 and alarms["Fault codes"]["verdict"] == "ok"
    assert alarms["Packs"]["verdict"] == "ok"
    assert any(a["alarm"] == "Packs (4/4 online)" for a in day_report["alarms"])
    assert alarms["Hours over 254 V"]["verdict"] == "ok"
    assert day_report["array_labels"] == ["MPPT1 · South", "MPPT2 · East", "MPPT3 · West"]
    south = day_report["mppt"][0]
    assert south["kwh"] == 60.3 and south["limit_a"] == 26
    assert day_report["stats"][1]["label"] == "MPPT1 · South"
    # The headline chips come from the alarm panel
    chips = {c["label"]: c["status"] for c in day_report["chips"]}
    assert chips["No faults, warnings or outages"] == "ok"
    assert not any(label.endswith(" 0") for label in chips)


def _day_ctx(settings: dict | None = None, edit=None) -> object:
    """The real 09-26 day as a Ctx, optionally with its rows edited first."""
    _header, rows = analyzer.parse_export((FIXTURES / "day-2026-09-26.xls").read_bytes())
    if edit:
        edit(rows)
    return analyzer._build_ctx(analyzer.Log(rows), {**SETTINGS, **(settings or {})}, DAY, DAY)


def _peak_row(rows: list[dict]) -> int:
    return max(range(len(rows)), key=lambda i: analyzer._num(rows[i].get("vacr")) or 0)


def test_heatsink_at_96c_is_watch():
    def hot(rows):
        rows[len(rows) // 2]["tradiator2"] = "96"
    check = analyzer.rule_inverter_heatsink(_day_ctx(edit=hot))
    assert check.severity == "watch"
    assert check.title == "Heatsink 2 runs hot"


def test_heatsink_code_w013_is_act_regardless_of_temperature():
    def code(rows):
        rows[120]["warningCode"] = f"0x{1 << 13:X}"
    check = analyzer.rule_inverter_heatsink(_day_ctx(edit=code))
    assert check.severity == "act"
    assert "W013" in check.title


def test_voltage_261_is_watch():
    def v(rows):
        rows[_peak_row(rows)]["vacr"] = "261"
    check = analyzer.rule_grid_high_voltage(_day_ctx(edit=v))
    assert check.severity == "watch"
    assert check.result == "Peak 261.0 V · 3.0 V below the 264 V trip (assumed)"
    assert "tap" not in check.detail and all("utility" not in a for a in check.actions)


def test_voltage_264_or_w017_is_act():
    def v(rows):
        rows[_peak_row(rows)]["vacr"] = "264"
    assert analyzer.rule_grid_high_voltage(_day_ctx(edit=v)).severity == "act"

    def code(rows):
        rows[_peak_row(rows)]["warningCode"] = f"0x{1 << 17:X}"
    check = analyzer.rule_grid_high_voltage(_day_ctx(edit=code))
    assert check.severity == "act"
    assert check.title == "Grid over-voltage code (W017)"


def test_three_day_pattern_at_258_is_ok():
    content = (FIXTURES / "pack-dropout-2026-08-24_27.xls").read_bytes()
    _header, rows = analyzer.parse_export(content)
    for r in rows:
        v = analyzer._num(r.get("vacr"))
        if v is not None and v > 254:
            r["vacr"] = "258"  # hours above 254 V on every afternoon
    ctx = analyzer._build_ctx(analyzer.Log(rows), SETTINGS, date(2026, 8, 24), date(2026, 8, 27))
    check = analyzer.rule_grid_high_voltage(ctx)
    assert check.severity == "ok"
    assert check.result.startswith("Peak 258.0 V")


def test_stored_temp_imbalance_is_ignored():
    check = analyzer.rule_inverter_heatsink(_day_ctx({"temp_imbalance": 0.5}))
    assert check.severity == "ok"


def test_dropout_alarm_row(dropout_report):
    row = next(a for a in dropout_report["alarms"] if a["alarm"].startswith("Packs"))
    assert row["alarm"] == "Packs (1 pack out)"
    assert row["verdict"] == "act"

def test_fahrenheit_report():
    content = (FIXTURES / "day-2026-09-26.xls").read_bytes()
    r = analyzer.build_report({"anon": [content]}, {**SETTINGS, "temp_unit": "F"}, DAY, DAY)
    assert r["temp_unit"] == "°F"
    temps = {t["sensor"]: t for t in r["temperatures"]}
    assert temps["Heatsink 1"]["max"] == pytest.approx(163.4)
    assert temps["Heatsink 1"]["unit"] == "°F"
    assert temps["Heatsink 1"]["watch"] == pytest.approx(203)
    facts = dict(analyzer.rule_inverter_heatsink(_day_ctx({"temp_unit": "F"})).facts)
    assert facts["Heatsink 1"] == "peak 163 °F at 12:13"
    assert "°F" in facts["Heatsink 1 vs others, overnight"]
    assert next(s for s in r["stats"] if s["label"] == "Heatsink max")["value"] == "163 °F"
    assert b"\xc2\xb0F" in charts.render_all(r["_chart_series"], {**SETTINGS, "temp_unit": "F"})["temperatures"]


def test_per_pack_limit_is_learned_when_not_set():
    content = (FIXTURES / "pack-dropout-2026-08-24_27.xls").read_bytes()
    r = analyzer.build_report({"anon": [content]}, {**SETTINGS, "pack_discharge_a": 0}, date(2026, 8, 24), date(2026, 8, 27))
    assert _finding(r, "battery_packs_online")["title"] == "Battery pack offline: 3 of 4 packs"


# --- Rev E: the inverter's own grid-protection settings (mocked Monitor Center parameter block)

gridprot = importlib.import_module("eg4sr.gridprot")

RAW = {
    "HOLD_GRID_VOLT_LIMIT1_HIGH": "2700",       # 270.0 V, 0.1 V units
    "HOLD_GRID_VOLT_LIMIT1_HIGH_TIME": "200",   # 2 s
    "HOLD_GRID_VOLT_LIMIT2_HIGH": "2880",
    "HOLD_GRID_VOLT_LIMIT2_HIGH_TIME": "16",
    "HOLD_GRID_VOLT_LIMIT3_HIGH": "2640",       # lower, but disabled (time 0)
    "HOLD_GRID_VOLT_LIMIT3_HIGH_TIME": "0",
    "HOLD_GRID_VOLT_MOV_AVG_HIGH": "2610",
    "HOLD_GRID_VOLT_CONN_LOW": "2112",
    "HOLD_GRID_VOLT_CONN_HIGH": "2520",
    "HOLD_RECONNECT_TIME": "300",
    "FUNC_VOLT_WATT_EN": "1",
    "HOLD_VW_V1": "2550", "HOLD_VW_P1": "100",
    "HOLD_VW_V2": "2640", "HOLD_VW_P2": "20",
}


def _gp(raw=None):
    return gridprot.interpret(RAW if raw is None else raw, 240)


def test_gridprot_picks_the_lowest_enabled_stage():
    gp = _gp()
    assert gp["trip"] == {"stage": 1, "volts": 270.0, "seconds": 2.0, "enabled": True}
    assert [s["enabled"] for s in gp["stages"]] == [True, True, False]
    assert gp["mov_avg_high"] == 261.0 and gp["connect_high"] == 252.0
    assert gp["volt_watt"]["enabled"] is True and gp["volt_watt"]["points"][0]["volts"] == 255.0


def test_gridprot_per_leg_values_and_missing_names():
    gp = gridprot.interpret({"HOLD_GRID_VOLT_LIMIT1_HIGH": "1320", "HOLD_GRID_VOLT_LIMIT1_HIGH_TIME": "200"}, 240)
    assert gp["trip"]["volts"] == 264.0  # 132 V per leg on a 240 V split-phase system
    assert gridprot.interpret({}, 240) is None
    assert gridprot.interpret({"HOLD_GRID_VOLT_LIMIT1_HIGH": "garbage"}, 240) is None


def test_inverter_trip_is_used_and_labelled():
    check = analyzer.rule_grid_high_voltage(_day_ctx({"grid_protection": _gp({**RAW, "HOLD_GRID_VOLT_MOV_AVG_HIGH": "2700"})}))
    assert check.result == "Peak 259.9 V · 10.1 V below the inverter's 270.0 V / 2 s trip (read from inverter)"
    facts = dict(check.facts)
    assert facts["Over-voltage stage 1"] == "270.0 V / 2 s"
    assert facts["Over-voltage stage 3"] == "264.0 V / 0 s (off)"
    assert facts["Reconnect window"] == "211.2–252.0 V after 300 s"
    assert facts["Volt-watt"] == "Export may be curtailed above 255.0 V"
    assert check.severity == "ok"  # watch is trip - 4 = 266 V


def test_user_setting_overrides_the_inverter():
    ctx = _day_ctx({"grid_protection": _gp(), "hv_act": 262})
    assert ctx.hv_act == 262 and ctx.hv_watch == 258 and ctx.trip_source == "your setting"
    assert analyzer.rule_grid_high_voltage(ctx).severity == "watch"


def test_moving_average_near_its_limit_is_watch():
    check = analyzer.rule_grid_high_voltage(_day_ctx({"grid_protection": _gp()}))  # avg limit 261 V
    assert check.severity == "watch"
    assert "moving-average limit" in check.detail
    assert "Highest 10-min average" in dict(check.facts)


def test_failed_read_falls_back_to_assumed():
    ctx = _day_ctx({"grid_protection": None})
    assert (ctx.hv_act, ctx.hv_watch, ctx.trip_source) == (264.0, 260.0, "assumed")


def test_report_carries_effective_thresholds(day_report):
    assert day_report["thresholds"] == {"hv_watch": 260.0, "hv_act": 264.0, "trip_source": "assumed", "trip_seconds": None,
                                        "output_ceiling_kw": SETTINGS["output_ceiling_kw"]}


def test_no_write_path_in_the_read_code():
    root = Path(__file__).parent.parent / "custom_components" / "eg4_solar_report"
    for name in ("gridprot.py", "api.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "write_parameter" not in text and "set_" not in text, name


def test_gridprot_live_flexboss21_block():
    """The block a real FlexBOSS21 returned (IEEE 1547 Category III settings), volts and 10 ms units."""
    raw = {"HOLD_GRID_VOLT_LIMIT1_HIGH": "264", "HOLD_GRID_VOLT_LIMIT1_HIGH_TIME": "1300",
           "HOLD_GRID_VOLT_LIMIT2_HIGH": "288", "HOLD_GRID_VOLT_LIMIT2_HIGH_TIME": "16",
           "HOLD_GRID_VOLT_LIMIT1_LOW": "211.2", "HOLD_GRID_VOLT_LIMIT1_LOW_TIME": "2100",
           "HOLD_GRID_VOLT_LIMIT2_LOW": "120", "HOLD_GRID_VOLT_LIMIT2_LOW_TIME": "200",
           "HOLD_GRID_VOLT_MOV_AVG_HIGH": "264", "HOLD_GRID_VOLT_CONN_LOW": "220", "HOLD_GRID_VOLT_CONN_HIGH": "252",
           "HOLD_RECONNECT_TIME": "300"}
    gp = gridprot.interpret(raw, 240)
    assert gp["trip"] == {"stage": 1, "volts": 264.0, "seconds": 13.0, "enabled": True}
    assert gp["stages"][1]["seconds"] == 0.16
    assert [s["volts"] for s in gp["low_stages"]] == [211.2, 120.0]  # 0.5 pu low limit is not doubled
    assert gp["low_stages"][0]["seconds"] == 21.0
    assert (gp["connect_low"], gp["connect_high"], gp["mov_avg_high"]) == (220.0, 252.0, 264.0)
    assert gp["volt_watt"] == {"enabled": None, "points": []}


# --- Rev F: what it means for the house

def _day_report(extra=None):
    content = (FIXTURES / "day-2026-09-26.xls").read_bytes()
    return analyzer.build_report({"anon": [content]}, {**SETTINGS, **(extra or {})}, DAY, DAY)


def _stat(report, label):
    return next(s for s in report["stats"] if s["label"] == label)


def test_backup_readiness_uses_the_off_grid_cutoff_and_night_load():
    r = _day_report({"off_grid_cutoff": 2, "off_grid_cutoff_source": "inverter", "soc_floor": 20, "battery_kwh": 64.3})
    b = r["backup"]
    assert b["cutoff"] == 2 and b["cutoff_source"] == "inverter"
    assert b["night_kw"] == pytest.approx(1.69, abs=0.02)
    assert b["kwh"] == pytest.approx((99 - 2) / 100 * 64.3, abs=0.1)
    assert b["hours"] == pytest.approx(b["kwh"] / b["night_kw"], abs=0.2)
    assert b["floor_hours"] == pytest.approx((20 - 2) / 100 * 64.3 / b["night_kw"], abs=0.2)
    tile = _stat(r, "Backup now")
    assert tile["value"] == f"{b['hours']:.0f} h" and "at 20 % floor" in tile["sub"] and "assumed" not in tile["sub"]
    note = next(f for f in r["findings"] if f["id"] == "note_backup")
    assert "outage load-shedding is not counted" in note["detail"]


def test_backup_cutoff_falls_back_to_assumed_10():
    r = _day_report({"battery_kwh": 64.3})
    assert r["backup"]["cutoff"] == 10 and r["backup"]["cutoff_source"] == "assumed"
    assert "(10 % cutoff assumed)" in _stat(r, "Backup now")["sub"]


def test_self_sufficiency_tile_and_column():
    r = _day_report()
    assert _stat(r, "Self-sufficiency")["value"] == "95.1 %"
    assert r["daily"][0]["self_pct"] == 95.1
    d = analyzer.build_report({"anon": [(FIXTURES / "pack-dropout-2026-08-24_27.xls").read_bytes()]}, SETTINGS,
                              date(2026, 8, 24), date(2026, 8, 27))
    assert [x["self_pct"] for x in d["daily"]] == [95.6, 100.0, 90.9, 96.3]


def test_soc_tile_shows_the_low_and_the_floor():
    r = _day_report({"soc_floor": 20})
    tile = _stat(r, "Battery SOC")
    assert tile["value"] == "46 → 100 %"
    assert "low Sep 26 08:44" in tile["sub"] and "floor 20 %" in tile["sub"] and "floor not reached" in tile["sub"]
    r = _day_report({"soc_floor": 46})
    assert "reached the floor on 1 night (reserve held)" in _stat(r, "Battery SOC")["sub"]
    # No floor known and none held in the log: just the low
    assert _stat(_day_report(), "Battery SOC")["sub"] == "low Sep 26 08:44"


def test_battery_cycles_period_and_lifetime():
    r = _day_report({"battery_kwh": 64.3})
    chg = r["daily"][0]["charge"]
    assert r["cycles"]["period"] == round(chg / 64.3, 1)
    _h, rows = analyzer.parse_export((FIXTURES / "day-2026-09-26.xls").read_bytes())
    life = max(analyzer._num(x["eChgAll"]) for x in rows)
    assert r["cycles"]["lifetime"] == round(life / 64.3) == 115  # eChgAll, not the BMS CycleCnt (which reads 0)
    assert _stat(r, "Battery cycles")["sub"].endswith("115 lifetime to Sep 26")
    assert r["cycles"]["lifetime_as_of"] == "Sep 26" and "eChgAll" in r["cycles"]["lifetime_source"]


def test_firmware_in_report_and_change_chip():
    r = _day_report({"firmware": "FAAB-2727"})
    assert r["firmware"] == "FAAB-2727"
    assert not any(c["label"].startswith("Firmware") for c in r["chips"])
    def chips(**when):
        changed = {"from": "FAAB-2727", "to": "FAAB-2801", **when}
        r = _day_report({"firmware": "FAAB-2801", "firmware_changed": changed})
        return [c for c in r["chips"] if c["label"].startswith("Firmware")]

    assert chips(date="Sep 26", on="2026-09-26") == [
        {"label": "Firmware changed FAAB-2727 → FAAB-2801 (Sep 26)", "status": "info"}
    ]
    assert chips(date="Sep 27", on="2026-09-27")  # noticed by the report run the morning after
    # Not on reports for other days, and not for changes saved before the full date was kept
    assert not chips(date="Sep 20", on="2026-09-20")
    assert not chips(date="Oct 20", on="2026-10-20")
    assert not chips(date="Sep 26")


def _codes(history=None, bits=None, end=DAY):
    ctx = _ctx_with_codes(bits or {100: 1 << 20})
    ctx.settings = {**ctx.settings, "code_history": history or {}}
    ctx.end = end
    return ctx, analyzer.code_occurrences(ctx, "warning")[0]


def test_a_short_warning_that_keeps_coming_back_is_a_pattern():
    _ctx, once = _codes()
    assert once["verdict"] in ("ok", "info") and once["days_30"] == 1 and not once["repeating"]
    history = {"W020": ["2026-07-01", "2026-09-10", "2026-09-12", "2026-09-26", "2026-10-30", "bad"], "W004": ["2026-09-11"]}
    ctx, again = _codes(history)
    # Today, Sep 10 and Sep 12; July is too old and October is after this report
    assert again["days_30"] == 3 and again["repeating"] and again["verdict"] == "watch"
    assert "3 days in the last 30 (Sep 10, Sep 12, Sep 26)" in again["why"]
    chk = analyzer.rule_inverter_warnings(ctx)
    assert chk.severity == "watch" and chk.title == "W020 Insulation resistance low: 3 days in the last 30"


def test_codes_explained_by_the_grid_do_not_build_a_pattern():
    ctx = _ctx_with_codes({200: 1 << 17})
    ctx.hv_act = 255
    ctx.settings = {**ctx.settings, "code_history": {"W017": ["2026-09-10", "2026-09-12", "2026-09-14"]}}
    occ = analyzer.code_occurrences(ctx, "warning")[0]
    assert occ["days"] == [] and not occ["repeating"] and occ["verdict"] == "ok"


def test_one_long_warning_is_not_called_recurring():
    ctx, occ = _codes(bits={i: 1 for i in range(100, 105)})
    assert occ["classification"] == "single" and occ["why"].startswith("W000 once, for ")
    assert analyzer.rule_inverter_warnings(ctx).result.startswith("W000 once, ")


def test_code_history_keeps_each_day_once_and_forgets_old_ones():
    rows = [{"code": "W020", "days": ["2026-09-26"]}, {"code": "W017", "days": []}, {"code": "BMSEvent1 0x01"}]
    before = {"W020": ["2025-01-01", "2026-09-26"], "W000": ["2025-01-01"]}
    assert analyzer.merge_code_history(before, rows, DAY) == {"W020": ["2026-09-26"]}
    assert before["W020"][0] == "2025-01-01"


def test_a_floor_raised_during_the_period_is_not_applied_to_earlier_days():
    r = _day_report({"soc_floor": 60})  # the bank went down to 46 % that morning, so the floor was lower then
    assert "floor now 60 %, lower earlier in the period" in _stat(r, "Battery SOC")["sub"]
    assert not any(f["id"] == "note_low_soc" and "08:" in f["detail"] for f in r["findings"])


def _big_load(**settings):
    def edit(rows):
        for r in rows:
            r["pLoad"] = "1000"
        for r in rows[10:40]:
            r.update({"pLoad": "10000", "pToUser": "22000", "pDisCharge": "0", "SOC(%)": "50%"})

    return analyzer.rule_battery_grid_carrying_load(_day_ctx({"battery_kwh": 60, "import_rate": 0.1, **settings}, edit))


def test_big_loads_only_claim_what_the_battery_could_give():
    at_floor = _big_load(soc_floor=50)
    assert at_floor.action == "None." and "little to add" in at_floor.detail
    spare = _big_load(soc_floor=30)
    assert "up to 12 kWh above its floor" in spare.action and "$1.20" in spare.action and "refilling" in spare.action
    # 22 kW came from the grid, but only the 10 kW load counts; the rest was charging the battery
    ctx = _day_ctx()
    assert float(spare.result.split("), ")[1].split(" kWh")[0]) == pytest.approx(30 * ctx.log.interval / 60 * 10, rel=0.15)


def test_backup_hours_leave_out_car_charging():
    def edit(rows):
        for r in rows[10:30]:
            r["pLoad"] = "12000"

    assert analyzer.backup_readiness(_day_ctx({"battery_kwh": 60}, edit))["night_kw"] < 2.5


def test_a_battery_temperature_that_never_changes_is_left_out(day_report):
    ctx = _day_ctx(edit=lambda rows: [r.update({"tBat": "5"}) for r in rows])
    assert "Battery (BT)" not in [t["sensor"] for t in analyzer.temperatures(ctx)]
    assert not any(analyzer._series(ctx)["tbat"])


# Array balance and open string (SPEC-025): synthetic days, no real data


def _sun_rows(days: int, edit=None) -> list[dict]:
    """Clear days, 5-minute samples 07:00-18:00. South is the reference; East leads in the morning, West after noon."""
    import math
    from datetime import datetime, timedelta
    rows = []
    for d in range(days):
        day = date(2026, 6, 1) + timedelta(days=d)
        for m in range(7 * 60, 18 * 60, 5):
            t = datetime.combine(day, datetime.min.time()) + timedelta(minutes=m)
            sun = math.sin(math.pi * (m - 7 * 60) / (11 * 60))
            south = 8000 * sun
            east = south * (0.9 - 0.04 * (t.hour - 7))
            west = south * (0.3 + 0.05 * (t.hour - 7))
            row = {"_t": t, "ppv1": south, "ppv2": east, "ppv3": west, "vpv1": 380.0, "vpv2": 360.0, "vpv3": 340.0}
            if edit:
                edit(d, t, row)
            rows.append(row)
    return rows


def _arrays_ctx(rows: list[dict]) -> object:
    t0, t1 = rows[0]["_t"].date(), rows[-1]["_t"].date()
    return analyzer._build_ctx(analyzer.Log(rows), SETTINGS, t0, t1)


def test_arrays_one_cloudy_afternoon_on_west_is_not_a_flag():
    def cloud(d, t, row):
        if d == 6 and t.hour >= 13:
            row["ppv3"] *= 0.3
    chk = analyzer.rule_arrays_balance(_arrays_ctx(_sun_rows(8, cloud)))
    assert chk.severity in ("ok", "info")
    assert chk.result == "No array stood out against its usual output"


def test_arrays_west_at_40_percent_two_clear_days_is_watch():
    def weak(d, t, row):
        if d in (5, 6):
            row["ppv3"] *= 0.4
    chk = analyzer.rule_arrays_balance(_arrays_ctx(_sun_rows(8, weak)))
    assert chk.severity == "watch"
    assert "West" in chk.title and "East" not in chk.title
    assert "compared with its own usual output at the same time of day" in chk.detail
    assert "Cloud lowers all arrays together" not in chk.detail


def test_arrays_east_and_west_low_together_is_not_a_flag():
    def haze(d, t, row):
        if d in (5, 6):
            row["ppv2"] *= 0.4
            row["ppv3"] *= 0.4
    chk = analyzer.rule_arrays_balance(_arrays_ctx(_sun_rows(8, haze)))
    assert chk.severity == "info"


def test_arrays_too_few_days_to_compare():
    chk = analyzer.rule_arrays_balance(_arrays_ctx(_sun_rows(3)))
    # Not judged, so it must not show as a pass
    assert chk.severity == "no_data" and chk.result.startswith("Not checked: not enough clear days")


def test_open_string_is_act_and_healthy_strings_are_ok():
    assert analyzer.rule_arrays_open_string(_arrays_ctx(_sun_rows(2))).severity == "ok"

    def open_west(d, t, row):
        if d == 1 and 11 <= t.hour < 12:
            row["vpv3"], row["ppv3"] = 2.0, 0.0
    chk = analyzer.rule_arrays_open_string(_arrays_ctx(_sun_rows(2, open_west)))
    assert chk.severity == "act" and "West" in chk.title


def test_cold_derate_is_not_a_dropout():
    """Nov 14: cold cells (14 °C) cut the discharge limit to 320 A while the charge limit stayed at 800 A.
    All four packs were online, so this is a derate (info), not 'pack offline' (act)."""
    content = (FIXTURES / "cold-derate-2026-11-14.xls").read_bytes()
    r = analyzer.build_report({"anon": [content]}, SETTINGS, date(2026, 11, 14), date(2026, 11, 14))
    f = _finding(r, "battery_packs_online")
    assert f["severity"] == "info"
    assert f["title"] == "Cold batteries limited discharge to 320 A"
    assert "not a dropout" in f["detail"]
    assert "offline" not in f["title"].lower()
    assert r["verdict"] != "act"
    row = next(a for a in r["alarms"] if a["alarm"].startswith("Packs"))
    assert row["alarm"] == "Packs (4/4 online, discharge limited)"
    assert row["verdict"] == "info"
    assert row["detail"] == "discharge limit 320 A of 800 A"


# --- Missing-column degradation (no_data) & build_report_from_rows ---


def _day_rows_without(*drop_cols: str) -> list[dict]:
    _header, rows = analyzer.parse_export((FIXTURES / "day-2026-09-26.xls").read_bytes())
    for row in rows:
        for col in drop_cols:
            row.pop(col, None)
    return rows


def test_build_report_from_rows_matches_build_report(day_report):
    _header, rows = analyzer.parse_export((FIXTURES / "day-2026-09-26.xls").read_bytes())
    from_rows = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)
    assert from_rows["verdict"] == day_report["verdict"]
    assert from_rows["counts"] == day_report["counts"]
    assert from_rows["checks"] == day_report["checks"]


def test_verdict_ignores_no_data():
    assert analyzer.verdict_for([Check("grid_outages", "no_data", "No data")]) == "healthy"
    assert analyzer.verdict_for([Check("grid_outages", "no_data", "No data"), Check("grid_high_voltage", "watch", "x")]) == "watch"
    checks = [Check("grid_high_voltage", "no_data", "No data")]
    analyzer.apply_known_issues(checks, {"grid_high_voltage"})
    assert checks[0].severity == "no_data"


@pytest.mark.parametrize("col", ["vacr", "SOC(%)", "ppv1", "ePv1Day"])
def test_missing_formerly_required_columns_do_not_crash(col):
    r = analyzer.build_report_from_rows(_day_rows_without(col), SETTINGS, DAY, DAY)
    assert len(r["checks"]) == 22
    assert sum(r["counts"].values()) == 22
    no_data_ids = {c["id"] for c in r["checks"] if c["status"] == "no_data"}
    finding_ids = {f["id"] for f in r["findings"]}
    assert no_data_ids.isdisjoint(finding_ids)


def test_missing_min_cell_voltage_does_not_crash():
    r = analyzer.build_report_from_rows(_day_rows_without("MinCellVoltage"), SETTINGS, DAY, DAY)
    assert sum(r["counts"].values()) == 22
    assert _check(r, "battery_cell_balance")["status"] == "no_data"
    assert _check(r, "battery_cell_voltage")["status"] in ("ok", "watch", "act")


@pytest.mark.parametrize("drop_cols,expected_no_data", [
    (("vacr",), ("grid_outages", "grid_high_voltage", "grid_low_voltage")),
    (("fac",), ("grid_frequency",)),
    (("warningCode",), ("inverter_warnings", "grid_transient", "battery_pack_dropout")),
    (("faultCode",), ("inverter_faults",)),
    (("MaxCellVoltage", "MinCellVoltage"), ("battery_cell_balance", "battery_cell_voltage")),
    (("MaxCellTemp", "MinCellTemp"), ("battery_cell_temperature",)),
    (("SOH",), ("battery_soh",)),
    (("maxDischgCurr",), ("battery_packs_online",)),
    (("pLoad",), ("battery_grid_carrying_load",)),
    (("pinv",), ("inverter_output_ceiling",)),
    (("tradiator1", "tradiator2", "tradiator3"), ("inverter_heatsink",)),
    (("vpv1", "vpv2", "vpv3"), ("inverter_pv_voltage", "arrays_open_string")),
    (("ppv1", "ppv2", "ppv3"), ("arrays_balance", "arrays_open_string", "inverter_mppt_current")),
    (("ePv1Day", "ePv2Day", "ePv3Day"), ("data_counter_crosscheck",)),
    (("ePv1All", "ePv2All", "ePv3All"), ("data_counter_crosscheck",)),
])
def test_missing_columns_return_no_data_not_ok(drop_cols, expected_no_data):
    r = analyzer.build_report_from_rows(_day_rows_without(*drop_cols), SETTINGS, DAY, DAY)
    assert sum(r["counts"].values()) == 22
    for cid in expected_no_data:
        chk = _check(r, cid)
        assert chk["status"] == "no_data", (drop_cols, cid, chk)
        assert "No data" in chk["result"], (drop_cols, cid, chk)
    if "faultCode" in drop_cols:
        assert "with inverter faults" not in r["summary"]


def test_soc_read_ranges_cover_soc_cutoff_registers():
    from pylxpweb.constants import registers

    covered = {r for start, count in gridprot.SOC_READ_RANGES for r in range(start, start + count)}
    assert registers.HOLD_DISCHG_CUT_OFF_SOC_EOD in covered
    assert registers.HOLD_SOC_LOW_LIMIT_EPS_DISCHG in covered


def test_log_gap_does_not_shift_readings():
    """The charts break their lines at a logger gap; that must not touch the readings the figures are worked out from."""
    rows = [r for r in _day_rows_without() if not 2 <= r["_t"].hour < 3]
    rows[-1]["SOC(%)"] = 1  # the day's low is the very last sample
    r = analyzer.build_report_from_rows(rows, SETTINGS, DAY, DAY)
    soc = next(s for s in r["stats"] if s["label"] == "Battery SOC")
    last = max(row["_t"] for row in rows)
    assert _check(r, "data_gaps")["status"] != "ok"
    assert f"{last:%H:%M}" in soc["sub"]
    assert None in r["_chart_series"]["soc"]


def _with_grid_charging(kwh: float, bought: float):
    """The real day, with the battery also charged from the grid."""
    def edit(rows):
        for i, row in enumerate(rows):
            done = i / (len(rows) - 1)
            row["eRecDay"] = kwh * done
            row["eToUserDay"] = (analyzer._num(row.get("eToUserDay")) or 0) + bought * done
    return edit


def test_grid_power_into_the_battery_is_not_house_load():
    plain, charged = _day_ctx().daily[0], _day_ctx(edit=_with_grid_charging(40, 40)).daily[0]
    assert charged["import"] == pytest.approx(plain["import"] + 40, abs=0.1)
    assert charged["load"] == pytest.approx(plain["load"], abs=0.1)
    assert 0 <= charged["self_pct"] <= 100
    # Charged by a generator: only what the grid delivered can come off
    assert _day_ctx(edit=_with_grid_charging(500, 0)).daily[0]["load"] >= 0


def test_a_day_counter_that_resets_late_does_not_bring_yesterday_along():
    def edit(rows):
        rows[0].update({"eInvDay": 90, "eToUserDay": 70, "ePv1Day": 80})
    plain, late = _day_ctx(), _day_ctx(edit=edit)
    assert late.daily == plain.daily
    assert analyzer.rule_data_counter_crosscheck(late).result == analyzer.rule_data_counter_crosscheck(plain).result
    # Later in the day a dip is a bad reading, not a reset
    times = [datetime(2026, 9, 26, h) for h in (0, 5, 12, 13, 14)]
    assert analyzer._day_total([0, 4, 9, 0, 8], times) == 9


@pytest.mark.parametrize("carried", [None, 3.0, 10.0, 25.0])
def test_a_late_reset_is_not_a_counter_mismatch(carried):
    parallel_tests = importlib.import_module("test_parallel")
    rows = parallel_tests.rows()
    for r in rows:
        r["ePv1All"], r["ePv2All"] = 1000 + r["ePv1Day"], 500 + r["ePv2Day"]
    if carried is not None:
        rows[0]["ePv1Day"] = rows[1]["ePv1Day"] = carried
    report = analyzer.build_report_from_rows(rows, parallel_tests.SETTINGS, parallel_tests.DAY, parallel_tests.DAY)
    assert next(c for c in report["checks"] if c["id"] == "data_counter_crosscheck")["status"] == "ok"


def test_house_load_is_never_negative():
    parallel_tests = importlib.import_module("test_parallel")
    rows = parallel_tests.rows(eInvDay=0, eToUserDay=1.0, eToGridDay=1.2, eChgDay=0)
    report = analyzer.build_report_from_rows(rows, parallel_tests.SETTINGS, parallel_tests.DAY, parallel_tests.DAY)
    assert report["daily"][0]["load"] == report["totals"]["load"] == 0


def test_the_battery_floor_reaches_the_sensor():
    parallel_tests = importlib.import_module("test_parallel")
    settings = {**parallel_tests.SETTINGS, "soc_floor": 40}
    report = analyzer.build_report_from_rows(parallel_tests.rows(), settings, parallel_tests.DAY, parallel_tests.DAY)
    assert report["soc_floor"] == 40


def test_backup_power_skips_yesterdays_count():
    parallel_tests = importlib.import_module("test_parallel")

    def load(stale):
        rows = parallel_tests.rows(Status="Battery Off Grid", vacr=0, fac=0, eInvDay=0, eToUserDay=0, eToGridDay=0)
        for i, r in enumerate(rows):
            r["eEpsDay"] = 20.0 if stale and i < 2 else i * 0.05
        report = analyzer.build_report_from_rows(rows, parallel_tests.SETTINGS, parallel_tests.DAY, parallel_tests.DAY)
        return report["daily"][0]["load"]
    assert load(True) == pytest.approx(load(False), abs=0.11)
