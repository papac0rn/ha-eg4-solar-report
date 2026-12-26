"""Solar inputs per inverter (names, parallel strings) and the notification list."""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace as NS

import pytest

analyzer = importlib.import_module("eg4sr.analyzer")
const = importlib.import_module("eg4sr.const")
parallel = importlib.import_module("eg4sr.parallel")

TWO = {"inverters": ["1111111111", "2222222222"], "array_names": "South,West"}


def test_older_setup_uses_its_names_for_every_inverter():
    same = {"array_names": ["South", "West"], "strings_per_input": [], "mppt_limits_a": [26, 15], "pack_count": None}
    assert const.pv_inputs_for({**TWO, "mppt_limits_a": "26,15"}) == [same, same]
    assert const.pv_inputs_for({}) == [{"array_names": [], "strings_per_input": [], "mppt_limits_a": [], "pack_count": None}]


def test_configure_wins_over_setup():
    setup = {**TWO, "pv_inputs": [{"array_names": ["A", "B"], "strings_per_input": [1, 2]}]}
    first = const.pv_inputs_for(setup)[0]
    assert (first["array_names"], first["strings_per_input"]) == (["A", "B"], [1, 2])
    assert const.pv_inputs_for(setup)[1]["array_names"] == ["South", "West"]
    opts = {"pv_inputs": [{"array_names": ["C"], "strings_per_input": [2]}] * 2}
    assert [i["array_names"] for i in const.pv_inputs_for(setup, opts)] == [["C"], ["C"]]


def test_each_inverter_gets_its_own_names_and_strings():
    settings = {"array_names": ["A"], "strings_per_input": [1], "pv_inputs": [
        {"array_names": ["A"], "strings_per_input": [1]}, {"array_names": ["East + West"], "strings_per_input": [2]}]}
    assert parallel._member_settings(settings, 0, 2, True)["array_names"] == ["A"]
    second = parallel._member_settings(settings, 1, 2, True)
    assert (second["array_names"], second["strings_per_input"]) == (["East + West"], [2])


def test_parallel_strings_are_named_in_the_current_check(monkeypatch):
    monkeypatch.setattr(analyzer, "_mppt_currents", lambda c: [[40.0], [10.0]])
    c = NS(settings={"mppt_limits_a": [35, 35], "strings_per_input": [2, 1]}, array_names=["East + West", "South"],
           log=NS(t=[None]))
    check = analyzer.rule_inverter_mppt_current(c)
    assert check.severity == "watch" and "2 parallel strings add up" in check.detail
    assert check.facts[0][1] == "max 40.0 A of 35 A, 2 strings in parallel"
    assert check.facts[1][1] == "max 10.0 A of 35 A"


@pytest.fixture
def flow_mod():
    pytest.importorskip("homeassistant")
    try:
        return importlib.import_module("eg4sr.config_flow")
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")


class _States:
    def __init__(self, *states):
        self._states = states

    def async_all(self, domain=None):
        return [s for s in self._states if s.entity_id.startswith(f"{domain}.")]

    def get(self, entity_id):
        return next((s for s in self._states if s.entity_id == entity_id), None)


def _hass():
    services = {"notify": {"mobile_app_my_phone": 1, "send_message": 1, "persistent_notification": 1}}
    return NS(services=NS(async_services=lambda: services), states=_States(NS(entity_id="notify.tv", name="Living room TV")))


def test_notify_list(flow_mod):
    def values(current):
        return [o["value"] for o in flow_mod._notify_selector(_hass(), current).config["options"]]

    assert set(values("none")) == {"none", "notify.mobile_app_my_phone", "notify.persistent_notification", "notify.tv"}
    assert "notify.gone" in values("notify.gone")  # a choice that is missing now isn't lost on saving
    assert flow_mod._notify_value("mobile_app_my_phone") == "notify.mobile_app_my_phone"
    assert flow_mod._notify_value("") == flow_mod._notify_value(None) == "none"


def test_input_errors(flow_mod):
    read = flow_mod._read_inputs
    assert read({"array_names": "A, B", "strings_per_input": "2, 1"}) == (
        {"array_names": ["A", "B"], "strings_per_input": [2, 1], "mppt_limits_a": []}, {})
    assert read({"array_names": "A, B"})[1] == {}
    for bad in ("2", "2,x", "2,0", "2,1.5"):
        assert read({"array_names": "A, B", "strings_per_input": bad})[1] == {"strings_per_input": "bad_strings"}
    assert read({"array_names": " ,"})[1] == {"array_names": "no_arrays"}
    assert read({"array_names": "A, B, C, D"})[1] == {"array_names": "too_many_arrays"}
    assert read({"array_names": "A, B", "mppt_limits_a": "26, 0"})[0]["mppt_limits_a"] == [26, 0]
    for bad in ("26", "26, -1", "26, nan", "26, inf", "26, x"):
        assert read({"array_names": "A, B", "mppt_limits_a": bad})[1] == {"mppt_limits_a": "bad_mppt_limits"}


def _suggested(page):
    return {str(k): k.description["suggested_value"] for k in page["data_schema"].schema if k.description}


def test_setup_asks_once_per_inverter(flow_mod):
    flow = flow_mod.Eg4SolarReportConfigFlow()
    flow.async_show_form = lambda **kw: kw
    flow._data = {"inverters": ["1111111111", "2222222222"], "system_type": "12000XP"}
    run = lambda coro: asyncio.run(coro)  # noqa: E731
    first = run(flow.async_step_arrays())
    assert "Inverter 1 of 2" in first["description_placeholders"]["inverter"]
    typed = {"array_names": "E + W, South", "strings_per_input": "2,1", "mppt_limits_a": "35,35", "pv_max_v": 480,
             "output_ceiling_kw": 12}
    again = run(flow.async_step_arrays({**typed, "strings_per_input": "2", "pv_max_v": 450}))
    assert again["errors"] == {"strings_per_input": "bad_strings"}
    assert again["data_schema"]({})["pv_max_v"] == 450  # a mistake doesn't undo the other fields
    emptied = {k: v for k, v in typed.items() if k != "mppt_limits_a"}
    again = run(flow.async_step_arrays({**emptied, "strings_per_input": "2"}))
    assert _suggested(again)["mppt_limits_a"] == ""  # nor bring back a field the user emptied
    second = run(flow.async_step_arrays(typed))
    assert second["step_id"] == "arrays_next" and "2222" in second["description_placeholders"]["inverter"]
    assert _suggested(second) == {"strings_per_input": "2, 1", "mppt_limits_a": "35, 35"}
    wrong = run(flow.async_step_arrays_next({"array_names": "A, B, C, D"}))
    assert wrong["step_id"] == "arrays_next" and _suggested(wrong) == {"strings_per_input": "", "mppt_limits_a": ""}
    assert run(flow.async_step_arrays_next({"array_names": "Barn, Shed, Roof", "mppt_limits_a": "26, 26, 15"}))["step_id"] == "grid"
    assert flow._data["pv_inputs"] == [
        {"array_names": ["E + W", "South"], "strings_per_input": [2, 1], "mppt_limits_a": [35, 35]},
        {"array_names": ["Barn", "Shed", "Roof"], "strings_per_input": [], "mppt_limits_a": [26, 26, 15]}]
    assert flow._data["array_names"] == "E + W,South" and "strings_per_input" not in flow._data


def test_configure_pages(flow_mod, monkeypatch):
    entry = NS(data=TWO, options={"notify_service": "mobile_app_my_phone"})
    monkeypatch.setattr(flow_mod.Eg4SolarReportOptionsFlow, "config_entry", entry, raising=False)
    flow = flow_mod.Eg4SolarReportOptionsFlow()
    flow.async_show_form = lambda **kw: kw
    page = asyncio.run(flow.async_step_settings({"notify_service": "none", "temp_unit": "f"}))
    assert page["step_id"] == "inputs" and "notify_service" not in flow._opts
    assert page["data_schema"]({}) == {"array_names": "South, West"}
    page = asyncio.run(flow.async_step_inputs({"array_names": "A, B", "strings_per_input": "2, 2"}))
    assert "Inverter 2 of 2" in page["description_placeholders"]["inverter"]
    page = asyncio.run(flow.async_step_inputs({"array_names": "C, D"}))
    assert page["step_id"] == "temperatures"
    assert flow._opts["pv_inputs"][0]["strings_per_input"] == [2, 2] and flow._opts["pv_inputs"][1]["array_names"] == ["C", "D"]


def test_configure_can_empty_optional_fields_and_asks_packs_per_bank(flow_mod, monkeypatch):
    kept = {"outage_entity": "binary_sensor.x", "known_issues": "grid_outages", "floor_entity": "number.x"}
    entry = NS(data={**TWO, "shared_battery": False, "pack_count": 5}, options=kept)
    monkeypatch.setattr(flow_mod.Eg4SolarReportOptionsFlow, "config_entry", entry, raising=False)
    monkeypatch.setattr(flow_mod.ha_eg4, "battery_bank", lambda _h, _s: None)
    flow = flow_mod.Eg4SolarReportOptionsFlow()
    flow.hass, flow.async_show_form = _hass(), lambda **kw: kw
    page = asyncio.run(flow.async_step_settings({"notify_service": "none", "temp_unit": "f"}))
    assert not kept.keys() & flow._opts.keys()
    assert page["data_schema"]({})["pack_count"] == 3
    page = asyncio.run(flow.async_step_inputs({"array_names": "A", "pack_count": 4}))
    assert page["data_schema"]({})["pack_count"] == 2
    asyncio.run(flow.async_step_inputs({"array_names": "B", "pack_count": 2}))
    assert flow._opts["pack_count"] == 6 and [i["pack_count"] for i in flow._opts["pv_inputs"]] == [4, 2]


def test_push_uses_the_action_or_the_entity():
    pytest.importorskip("homeassistant")
    try:
        manager = importlib.import_module("eg4sr.coordinator").ReportManager
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")

    def push(target):
        calls = []

        async def call(domain, service, data, blocking):
            calls.append((domain, service, data))

        hass = _hass()
        hass.services = NS(async_call=call, has_service=lambda d, s: s == "mobile_app_my_phone")
        asyncio.run(manager._async_push(NS(entry=NS(options={"notify_service": target}), hass=hass), "T", "M"))
        return calls

    assert push("") == push("none") == push(None) == []
    msg = {"title": "T", "message": "M"}
    assert push("notify.mobile_app_my_phone") == push("mobile_app_my_phone") == [("notify", "mobile_app_my_phone", msg)]
    assert push("notify.tv") == [("notify", "send_message", {**msg, "entity_id": "notify.tv"})]


def test_old_limits_only_go_to_an_inverter_they_fit(flow_mod):
    const = importlib.import_module("eg4sr.const")
    stored = [{"array_names": ["South", "West"], "strings_per_input": []},
              {"array_names": ["Barn", "Shed", "Roof"], "strings_per_input": []}]
    one, two = const.pv_inputs_for({**TWO, "mppt_limits_a": "26,26", "pv_inputs": stored})
    assert one["mppt_limits_a"] == [26, 26] and two["mppt_limits_a"] == []
    for inputs in (one, two):
        assert flow_mod._read_inputs(flow_mod._as_typed(inputs))[1] == {}


def test_changing_to_a_shared_battery_asks_its_packs(flow_mod, monkeypatch):
    stored = [{"array_names": ["A"], "strings_per_input": [], "pack_count": 4}] * 2
    entry = NS(data={**TWO, "shared_battery": False, "pack_count": 8}, options={"pv_inputs": stored, "pack_count": 8})
    monkeypatch.setattr(flow_mod.Eg4SolarReportOptionsFlow, "config_entry", entry, raising=False)
    for seen, default in ((None, None), ({"packs": 4}, 4)):
        monkeypatch.setattr(flow_mod.ha_eg4, "battery_bank", lambda _h, _s, seen=seen: seen)
        flow = flow_mod.Eg4SolarReportOptionsFlow()
        flow.hass, flow.async_show_form = _hass(), lambda **kw: kw
        page = asyncio.run(flow.async_step_settings({"notify_service": "none", "temp_unit": "f", "shared_battery": True}))
        assert page["step_id"] == "shared_battery"
        field = next(iter(page["data_schema"].schema))
        assert (field.default() if default else field.default) == (default or flow_mod.vol.UNDEFINED)
        page = asyncio.run(flow.async_step_shared_battery({"pack_count": 5}))
        assert page["step_id"] == "inputs" and "pack_count" not in page["data_schema"].schema
        for _ in range(2):
            page = asyncio.run(flow.async_step_inputs({"array_names": "A"}))
        assert page["step_id"] == "temperatures" and flow._opts["pack_count"] == 5
        assert all("pack_count" not in i for i in flow._opts["pv_inputs"])
