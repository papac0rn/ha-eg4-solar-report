"""Parallel inverters: adding them up, checking each one, and setup without an EG4 login."""
from __future__ import annotations

import asyncio
import importlib
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

analyzer = importlib.import_module("eg4sr.analyzer")
parallel = importlib.import_module("eg4sr.parallel")
throttle = importlib.import_module("eg4sr.throttle")

DAY = date(2026, 9, 26)
A, B, C, D = "0000AA1111", "0000BB2222", "0000CC3333", "0000DD4444"
SETTINGS = {
    "array_names": ["South", "East"], "mppt_limits_a": [26, 26], "pv_max_v": 600, "output_ceiling_kw": 12,
    "pack_count": 4, "pack_discharge_a": 200, "cell_v_max": 3.65, "import_rate": 0.12, "export_credit": 0.05,
    "nominal_voltage": 240, "hv_watch": 0, "hv_act": 0, "utility_name": "the utility", "battery_kwh": 60,
    "known_issues": "", "temp_unit": "c",
}


def rows(scale: float = 1.0, shift_s: int = 0, skip=lambda t: False, days: int = 1, **over) -> list[dict]:
    out = []
    for d in range(days):
        midnight = datetime.combine(DAY + timedelta(days=d), datetime.min.time())
        for n in range(288):
            t = midnight + timedelta(minutes=5 * n, seconds=shift_s)
            if skip(t):
                continue
            sun = max(0.0, 1 - abs(n - 144) / 72)
            done = n / 287
            out.append({
                "_t": t, "Status": "PV Charge + Grid on", "vacr": 244, "fac": 60, "SOC(%)": 60, "SOH": 99,
                "ppv1": 3000 * sun * scale, "ppv2": 1000 * sun * scale, "vpv1": 380, "vpv2": 380, "vBat(V)": 53,
                "pinv": 2000 * scale, "prec": 0, "peps": 0, "pToGrid": 0, "pToUser": 500 * scale,
                "pCharge": 100 * scale, "pDisCharge": 0, "pLoad": 2500,
                "ePv1Day": 15 * done * scale, "ePv2Day": 5 * done * scale, "eInvDay": 48 * done * scale,
                "eToUserDay": 12 * done * scale, "eToGridDay": 0, "eChgDay": 2 * done * scale, "eDisChgDay": 0,
                "tinner": 30, "tradiator1": 40, "tradiator2": 38, "MaxCellTemp": 20, "MinCellTemp": 18,
                "MaxCellVoltage": 3.32, "MinCellVoltage": 3.31, "maxChgCurr": 800, "maxDischgCurr": 800,
                "faultCode": "0x0", "warningCode": "0x0", **over,
            })
    return out


def build(members, days=1, **settings):
    return parallel.build_report(members, {**SETTINGS, **settings}, DAY, DAY + timedelta(days=days - 1))


def check(report, check_id):
    return next(c for c in report["checks"] if c["id"] == check_id)


def test_one_inverter_is_the_plain_report():
    report = build({A: rows()})
    plain = analyzer.build_report_from_rows(rows(), SETTINGS, DAY, DAY)
    assert {k: v for k, v in report.items() if k != "generated_at"} == {k: v for k, v in plain.items() if k != "generated_at"}
    assert report["inverters"] == 1


def test_energy_is_the_sum_of_both():
    report = build({A: rows(1.0), B: rows(0.5, shift_s=95)})
    day = report["daily"][0]
    assert day["pv"] == pytest.approx(30, abs=0.2)
    assert day["load"] == pytest.approx(90, abs=0.5)
    assert day["import"] == pytest.approx(18, abs=0.2)
    assert day["peak_kw"] == pytest.approx(6, abs=0.1)
    assert day["arrays"] == [pytest.approx(20, abs=0.1), pytest.approx(10, abs=0.1)]
    assert report["inverters"] == 2 and report["summary"].startswith("2 inverters together.")
    assert [s["label"] for s in report["stats"]][1:3] == ["Inverter 1", "Inverter 2"]
    assert len(report["checks"]) == 22
    assert len(report["mppt"]) == 4


def test_load_comes_from_the_balance_not_from_adding_each_load():
    # Each inverter here calls the whole 2.5 kW its load; the sum would be wrong
    logs = [analyzer.Log(rows(0.5)), analyzer.Log(rows(0.5))]
    row = parallel.combine_rows(logs, True)[100]
    assert row["pLoad"] == pytest.approx(2500)
    assert row["SOC(%)"] == 60 and row["maxDischgCurr"] == 800


def test_a_problem_on_the_second_inverter_is_found_and_named():
    report = build({A: rows(), B: rows(tradiator1=95)})
    heatsink = check(report, "inverter_heatsink")
    assert heatsink["status"] in ("watch", "act")
    found = next(f for f in report["findings"] if f["id"] == "inverter_heatsink")
    assert found["title"].startswith("Inverter 2: ")
    assert "Inverter 1" not in found["detail"]


def test_each_inverter_has_its_own_warning_history():
    warned = rows(warningCode=f"0x{1 << 20:X}")
    earlier = [(DAY - timedelta(days=k)).isoformat() for k in (2, 4)]
    first_only = build({A: rows(), B: warned}, code_history={"W020": earlier})
    assert [c["days_30"] for c in first_only["codes"]] == [1]
    second = build({A: rows(), B: warned}, code_history={"2:W020": earlier})
    assert [c["days_30"] for c in second["codes"]] == [3]
    kept = analyzer.merge_code_history({}, second["codes"], DAY)
    assert kept == {"2:W020": [DAY.isoformat()]}


def test_a_missing_inverter_is_said_not_hidden():
    second_day = DAY + timedelta(days=1)
    report = build({A: rows(days=2), B: rows(days=2, skip=lambda t: t.date() == second_day)}, days=2)
    assert any(f["title"].startswith("Inverter 2 has no data for") for f in report["findings"])
    with pytest.raises(analyzer.AnalyzerError, match="Inverter 2"):
        build({A: rows(), B: []})


def test_a_gap_on_one_inverter_does_not_look_like_a_power_drop():
    gap = lambda t: t.hour == 12  # noqa: E731
    logs = [analyzer.Log(rows()), analyzer.Log(rows(skip=gap))]
    combined = {r["_t"].strftime("%H:%M"): r for r in parallel.combine_rows(logs, True)}
    assert "pinv" not in combined["12:30"] and "ppv1" not in combined["12:30"]
    assert combined["13:30"]["pinv"] == 4000
    # The day counter keeps the last count, so it never steps back
    counts = [r["eInvDay"] for r in combined.values()]
    assert counts == sorted(counts)


def test_separate_batteries_add_their_limits():
    logs = [analyzer.Log(rows()), analyzer.Log(rows())]
    assert parallel.combine_rows(logs, False)[0]["maxDischgCurr"] == 1600
    report = build({A: rows(), B: rows()}, shared_battery=False, battery_kwh=120, pack_count=8)
    assert check(report, "battery_packs_online")["status"] == "ok"


def test_four_inverters_keep_all_the_solar():
    report = build({A: rows(), B: rows(), C: rows(), D: rows()})
    assert report["daily"][0]["pv"] == pytest.approx(80, abs=0.2)
    assert report["array_names"] == ["Inverter 1", "Inverter 2", "Inverters 3–4"]
    assert report["array_labels"] == report["array_names"]


def test_both_downloads_are_reused():
    guard, now = throttle.RequestGuard(), datetime(2026, 9, 26, 12)
    guard.answered((A, DAY, DAY), now, b"a")
    guard.answered((B, DAY, DAY), now, b"b")
    assert guard.reusable((A, DAY, DAY), now) == b"a" and guard.reusable((B, DAY, DAY), now) == b"b"
    assert guard.reusable((A, DAY, DAY), now + timedelta(minutes=6)) is None


def test_the_longest_log_missing_a_day_does_not_hide_that_day():
    middle = DAY + timedelta(days=1)
    longest = rows(days=3, skip=lambda t: t.date() == middle)
    other = rows(days=3, skip=lambda t: t.date() != middle and t.minute % 15)
    assert len(longest) > len(other)
    report = build({A: longest, B: other}, days=3)
    assert [d["pv"] for d in report["daily"]] == [pytest.approx(v, abs=0.3) for v in (40, 20, 40)]
    assert any(f["title"].startswith("Inverter 1 has no data for") for f in report["findings"])


def test_the_longest_log_stopping_early_does_not_cut_the_day_short():
    report = build({A: rows(skip=lambda t: t.hour >= 14), B: rows(skip=lambda t: t.minute % 10)})
    assert report["through"].startswith(f"{DAY}T23:50")
    assert report["daily"][0]["arrays"][1] == pytest.approx(20, abs=0.3)
    assert any(f["title"].startswith("Inverter 1 has no data after 13:55") for f in report["findings"])


def test_a_sparse_log_does_not_lend_old_samples():
    logs = [analyzer.Log(rows()), analyzer.Log(rows(skip=lambda t: t.minute != 0))]
    summed = {r["_t"].minute for r in parallel.combine_rows(logs, True) if "pinv" in r}
    assert summed == {0, 5, 10, 50, 55}


def test_an_outage_on_one_inverter_is_named():
    data = rows()
    for row in data[100:110]:
        row.update({"vacr": 0, "fac": 0, "Status": "Battery Grid off"})
    report = build({A: rows(), B: data})
    assert any(f["title"].startswith("Inverter 2: 1 grid outage") for f in report["findings"])
    both = build({A: data, B: [dict(r) for r in data]})
    assert any(f["title"].startswith("1 grid outage") for f in both["findings"])


@pytest.mark.parametrize("has_rectifier", [True, False])
def test_charging_from_the_grid_is_not_house_load(has_rectifier):
    data = rows(pinv=0, ppv1=0, ppv2=0, pToUser=3000, pCharge=2000, prec=2000)
    if not has_rectifier:
        for row in data:
            del row["prec"]
    combined = parallel.combine_rows([analyzer.Log(data), analyzer.Log(data)], True)
    assert {r["pLoad"] for r in combined} == {2000}


# Setup from EG4 Web Monitor


def _import(name):
    pytest.importorskip("homeassistant")
    try:
        return importlib.import_module(name)
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")


def _state(entity_id, state="1", unit="W"):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes={"unit_of_measurement": unit})


def _hass(monkeypatch, ha_eg4):
    states, devices = [], []
    for serial in (B, A):
        states += [_state(f"sensor.eg4_12000xp_{serial.lower()}_{n}") for n in ("pv1_power", "ac_power")]
        devices.append(SimpleNamespace(identifiers={("eg4_web_monitor", serial)}, model="12000XP"))
        devices.append(SimpleNamespace(identifiers={("eg4_web_monitor", f"{serial}_battery_bank")}, model="Bank"))
    # A GridBOSS has no solar input, and other integrations' devices don't count
    states.append(_state("sensor.grid_boss_5555555555_ac_power"))
    devices.append(SimpleNamespace(identifiers={("eg4_web_monitor", "5555555555")}, model="Grid Boss"))
    devices.append(SimpleNamespace(identifiers={("other", A)}, model="Other"))
    monkeypatch.setattr(ha_eg4.dr, "async_get", lambda _h: SimpleNamespace(devices={n: d for n, d in enumerate(devices)}))
    return SimpleNamespace(states=SimpleNamespace(async_all=lambda _d: states))


def test_inverters_are_found_in_eg4_web_monitor(monkeypatch):
    ha_eg4 = _import("eg4sr.ha_eg4")
    assert ha_eg4.inverters(_hass(monkeypatch, ha_eg4)) == [
        {"serial": A, "model": "12000XP"}, {"serial": B, "model": "12000XP"}]


def test_setup_without_an_eg4_login(monkeypatch):
    ha_eg4, flow_mod = _import("eg4sr.ha_eg4"), _import("eg4sr.config_flow")
    flow = flow_mod.Eg4SolarReportConfigFlow()
    flow.hass = _hass(monkeypatch, ha_eg4)
    flow._async_current_entries = lambda: []

    async def unique_id(value):
        flow.used_id = value

    flow.async_set_unique_id = unique_id
    flow._abort_if_unique_id_configured = lambda: None
    flow.async_show_menu = flow.async_show_form = flow.async_create_entry = lambda **kw: kw
    assert asyncio.run(flow.async_step_user())["menu_options"] == ["web_monitor", "manual"]
    form = asyncio.run(flow.async_step_web_monitor())
    assert form["step_id"] == "system" and "shared_battery" in {str(k) for k in form["data_schema"].schema}
    form = asyncio.run(flow.async_step_system({
        "inverters": [A, B], "system_type": "Other", "parallel_count": 2, "gridboss": False, "shared_battery": True}))
    assert form["step_id"] == "battery"
    entry = asyncio.run(flow.async_step_location({"report_location": "none"}))
    assert entry["options"] == {"data_source": "recorder"}
    assert "username" not in entry["data"] and entry["data"]["inverters"] == [A, B]


def test_a_report_without_a_login_never_asks_eg4(monkeypatch):
    coordinator = _import("eg4sr.coordinator")
    asked = []

    async def fetch(_hass, serial, _start, _end, off_grid_volts):
        assert off_grid_volts == 180
        asked.append(serial)
        return rows()

    async def nothing(*_a, **_k):
        return None

    async def run(func, *args):
        return func(*args)

    monkeypatch.setattr(coordinator.recorder_source, "async_fetch_rows", fetch)
    monkeypatch.setattr(coordinator.ha_eg4, "firmware", lambda *_a: None)
    monkeypatch.setattr(coordinator.charts, "render_all", lambda *_a: {})
    monkeypatch.setattr(coordinator, "Store", lambda *_a: None)
    monkeypatch.setattr(coordinator, "async_create_clientsession", lambda _h: pytest.fail("no EG4 session is needed"))
    hass = SimpleNamespace(async_add_executor_job=run, bus=SimpleNamespace(async_fire=lambda *_a: None))
    entry = SimpleNamespace(data={"inverters": [A, B], "system_type": "12000XP"}, options={"data_source": "export"}, entry_id="x")
    manager = coordinator.ReportManager(hass, entry)
    assert manager.client is None
    manager._settings = lambda: dict(SETTINGS)
    manager._async_save = manager._async_push = nothing
    asyncio.run(manager.async_generate(period="Today", end_date=DAY))
    assert manager.error is None
    assert asked == [A, B] and manager.report["inverters"] == 2 and manager.report["data_source"] == "recorder"


@pytest.mark.parametrize(("shared", "kwh", "packs"), [(True, 60.0, 4), (False, 90.0, 6)])
def test_setup_adds_up_separate_batteries(monkeypatch, shared, kwh, packs):
    ha_eg4, flow_mod = _import("eg4sr.ha_eg4"), _import("eg4sr.config_flow")
    banks = {A: {"ah": 1172.0, "packs": 4, "kwh": 60.0, "source": "x"}, B: {"ah": 586.0, "packs": 2, "kwh": 30.0, "source": "x"}}
    monkeypatch.setattr(ha_eg4, "battery_bank", lambda _h, serial: banks[serial])
    flow = flow_mod.Eg4SolarReportConfigFlow()
    flow.hass = None
    flow.async_show_form = lambda **kw: kw
    ids, picked = [], [A, B] if shared else [B, A]

    async def set_id(value):
        ids.append(value)

    flow.async_set_unique_id, flow._abort_if_unique_id_configured = set_id, lambda: None
    form = asyncio.run(flow.async_step_system({"inverters": picked, "system_type": "Other", "shared_battery": shared}))
    assert ids == [f"web_monitor_{picked[0]}"]  # named after a picked inverter, so the others stay free
    assert form["step_id"] == "battery"
    values = {str(k): k.default() for k in form["data_schema"].schema}
    assert values["battery_kwh"] == kwh
    assert values.get("pack_count") == (packs if shared else None)
    limits = {"pack_discharge_a": 0, "cell_v_max": 3.65}
    page = asyncio.run(flow.async_step_battery({"battery_kwh": kwh, **limits, **({"pack_count": packs} if shared else {})}))
    for each in (2, 4):  # B first, as it was picked first
        shown = page["data_schema"]({})
        assert shown.get("pack_count") == (None if shared else each)
        send = asyncio.run
        page = send(flow.async_step_arrays(shown) if page["step_id"] == "arrays" else flow.async_step_arrays_next(shown))
    assert page["step_id"] == "grid" and flow._data["pack_count"] == packs


def test_diagnostics_hold_no_part_of_a_serial():
    diagnostics = _import("eg4sr.diagnostics")
    report = build({A: rows(), B: rows()})
    assert any("1111" in f["detail"] for f in report["findings"])
    manager = SimpleNamespace(report=report, state="healthy", error=None, period="Today", end_date=DAY,
                              last_generated=None, grid_protection_raw=None)
    entry = SimpleNamespace(runtime_data=manager, data={"inverters": [A, B], "plant_id": f"web_monitor_{A}"}, options={})
    text = str(asyncio.run(diagnostics.async_get_config_entry_diagnostics(None, entry)))
    assert "1111" not in text and "2222" not in text and "'inverters': 2" in text


def test_a_late_reset_on_one_inverter_is_not_counted_again():
    late = rows(0.8, days=2)
    for i in (0, 1, 288, 289):
        late[i].update(ePv1Day=45.0, eToUserDay=30.0)
    for shift in (0, 95):
        clean = build({A: rows(0.8, days=2), B: rows(0.75, days=2, shift_s=shift)}, days=2)["daily"]
        found = build({A: late, B: rows(0.75, days=2, shift_s=shift)}, days=2)["daily"]
        for key in ("pv", "import", "load"):
            assert [d[key] for d in found] == [pytest.approx(d[key], abs=0.11) for d in clean]


def test_chart_ceiling_is_for_all_inverters():
    assert build({A: rows(), B: rows()})["thresholds"]["output_ceiling_kw"] == 24
    assert build({A: rows()})["thresholds"]["output_ceiling_kw"] == 12


UNEVEN = {"shared_battery": False, "pack_count": 6, "pack_discharge_a": 200}


def _bank(packs, **over):
    return rows(maxDischgCurr=200 * packs, maxChgCurr=200 * packs, **over)


def test_banks_of_different_size_are_not_a_missing_pack():
    counts = [{"pack_count": 4}, {"pack_count": 2}]
    report = build({A: _bank(4), B: _bank(2)}, **UNEVEN, pv_inputs=counts)
    assert check(report, "battery_packs_online")["status"] == "ok"
    missing = build({A: _bank(4), B: _bank(1)}, **UNEVEN, pv_inputs=counts)
    assert check(missing, "battery_packs_online")["status"] == "act"
    assert parallel._member_settings({**UNEVEN, "battery_kwh": 90, "pv_inputs": counts}, 0, 2, False)["battery_kwh"] == 60


def test_an_uneven_pack_total_loses_no_pack():
    five = {**UNEVEN, "pack_count": 5}
    assert check(build({A: _bank(3), B: _bank(2)}, **five), "battery_packs_online")["status"] == "ok"
    assert parallel._member_settings({**five, "pack_count": 4}, 1, 2, False)["pack_count"] == 2


def _alarm(report, text):
    return next(a for a in report["alarms"] if text in a["alarm"])


def test_alarm_table_agrees_with_the_inverter_that_stands_out():
    lost = rows()
    for i in range(100, 110):
        lost[i].update(vacr=0, fac=0, Status="Battery Off Grid")
    for i in range(150, 170):
        lost[i]["vacr"] = 266
    lost_comms = rows(maxDischgCurr=0, maxChgCurr=0)
    for members in ({A: rows(), B: lost}, {A: lost, B: rows()}):
        name = "Inverter 2" if members[B] is lost else "Inverter 1"
        report = build(members)
        for text in ("Grid events", "Hours over"):
            row = _alarm(report, text)
            assert row["alarm"].startswith(name) and row["count"] == 1 and row["verdict"] in ("watch", "act")
        assert report["daily"][0]["v_max"] == 266
    row = _alarm(build({A: rows(), B: lost_comms}), "Packs")
    assert row["alarm"].startswith("Inverter 2") and row["count"] > 0 and row["verdict"] == "act"
    assert not any("Inverter" in a["alarm"] for a in build({A: rows(), B: rows()})["alarms"])


def test_known_issue_is_also_calm_in_the_alarm_table():
    report = build({A: rows(), B: rows(vacr=266)}, known_issues="grid_high_voltage")
    assert _alarm(report, "Hours over")["verdict"] == check(report, "grid_high_voltage")["status"] == "info"


@pytest.mark.parametrize(("seen", "total", "expected"), [
    ({A: 4, B: 2}, 6, [4, 2]), ({A: 4, B: 2}, 7, [None, None]), ({A: 4, B: None}, 4, [None, None])])
def test_an_older_setup_takes_the_packs_that_home_assistant_sees(monkeypatch, seen, total, expected):
    coordinator = _import("eg4sr.coordinator")
    monkeypatch.setattr(coordinator, "Store", lambda *_a: None)
    monkeypatch.setattr(coordinator.ha_eg4, "battery_bank", lambda _h, s: {"packs": seen[s]} if seen[s] else None)
    for name in ("soc_floor", "off_grid_cutoff"):
        monkeypatch.setattr(coordinator.ha_eg4, name, lambda *_a: None)
    data = {"inverters": [A, B], "system_type": "12000XP", "shared_battery": False, "pack_count": total, "array_names": "A,B"}
    hass = SimpleNamespace(states=SimpleNamespace(get=lambda _e: None), config=SimpleNamespace(latitude=None, longitude=None))
    manager = coordinator.ReportManager(hass, SimpleNamespace(data=data, options={"data_source": "recorder", "temp_unit": "f"}, entry_id="x"))
    settings = manager._settings()
    assert settings["pack_count"] == total and [i["pack_count"] for i in settings["pv_inputs"]] == expected


def _rows_of(report, text):
    return [a for a in report["alarms"] if text in a["alarm"]]


def test_the_same_alarm_at_other_times_shows_for_each_inverter():
    def one(at, **over):
        out = rows(maxDischgCurr=800, maxChgCurr=800)
        for i in range(at, at + 20):
            out[i].update(over)
        return out
    shared = {"shared_battery": True, "pack_count": 4, "pack_discharge_a": 200}
    lost = {"maxDischgCurr": 600, "maxChgCurr": 600}
    packs = _rows_of(build({A: one(50, **lost), B: one(150, **lost)}, **shared), "Packs")
    assert [a["alarm"].split(":")[0] for a in packs] == ["Inverter 1", "Inverter 2"]
    assert all(a["count"] == 1 and a["verdict"] == "act" for a in packs) and packs[0]["first"] != packs[1]["first"]
    outage = {"vacr": 0, "fac": 0, "Status": "Battery Off Grid"}
    grid = _rows_of(build({A: one(96, **outage), B: one(192, **outage)}), "Grid events")
    assert [(a["alarm"], a["count"], a["first"][11:16]) for a in grid] == [
        ("Inverter 1: Grid events", 1, "08:00"), ("Inverter 2: Grid events", 1, "16:00")]
    # One outage that both saw, logged a little apart, is one row
    both = {A: one(96, **outage), B: rows(shift_s=95)}
    for i in range(96, 116):
        both[B][i].update(outage)
    assert [a["alarm"] for a in _rows_of(build(both), "Grid events")] == ["Grid events"]


def test_no_alarm_row_contradicts_itself():
    quiet = build({A: rows(), B: rows()[:120] + rows()[180:]})
    for a in quiet["alarms"]:
        assert bool(a["count"]) == (a["verdict"] != "ok"), a
