"""Settings, the report sensor's attributes and the inverter step of the setup flow."""
from __future__ import annotations

import asyncio
import importlib
import json
import re
from types import SimpleNamespace

import pytest
from conftest import PKG_DIR

const = importlib.import_module("eg4sr.const")


def test_option_of_zero_wins_over_the_setup_value():
    data = {"battery_kwh": 64.3}
    assert const.option_or_data({"battery_kwh": 0}, data, "battery_kwh") == 0
    assert const.option_or_data({"battery_kwh": 50}, data, "battery_kwh") == 50
    assert const.option_or_data({}, data, "battery_kwh") == 64.3
    assert const.option_or_data({"battery_kwh": None}, data, "battery_kwh") == 64.3
    source = (PKG_DIR / "coordinator.py").read_text(encoding="utf-8")
    for key in ("BATTERY_KWH", "PACK_DISCHARGE_A", "CELL_V_MAX", "HV_WATCH", "HV_ACT"):
        assert f"option_or_data(opts, data, CONF_{key})" in source


def test_sensor_exposes_every_attribute_the_card_reads():
    card = (PKG_DIR / "frontend" / "eg4-solar-report-card.js").read_text(encoding="utf-8")
    sensor = (PKG_DIR / "sensor.py").read_text(encoding="utf-8")
    assert "a.temp_unit" in card
    used = set(re.findall(r"\ba\.([a-z_]+)\b(?!\()", card))
    exposed = set(re.findall(r'^            "([a-z_]+)":', sensor, re.M))
    report_keys = set(re.findall(r'^        "([a-z_]+)":', (PKG_DIR / "analyzer.py").read_text(encoding="utf-8"), re.M))
    assert not (used & report_keys) - exposed


def test_setup_asks_again_when_no_inverter_is_ticked():
    pytest.importorskip("homeassistant")
    try:
        flow_mod = importlib.import_module("eg4sr.config_flow")
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")
    flow = flow_mod.Eg4SolarReportConfigFlow()
    flow._inverters = [{"serial": "0000000000", "model": "FlexBOSS21"}]
    flow.async_show_form = lambda **kw: kw
    result = asyncio.run(flow.async_step_system({"inverters": [], "system_type": "Other", "parallel_count": 1, "gridboss": False}))
    assert result["step_id"] == "system"
    assert result["errors"] == {"inverters": "pick_inverter"}


def test_configure_can_empty_optional_fields(monkeypatch):
    pytest.importorskip("homeassistant")
    try:
        flow_mod = importlib.import_module("eg4sr.config_flow")
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")
    kept = {"outage_entity": "binary_sensor.x", "known_issues": "grid_outages", "floor_entity": "number.x",
            "notify_service": "notify.x", "weekly_enabled": True}
    entry = SimpleNamespace(data={}, options=kept)
    monkeypatch.setattr(flow_mod.Eg4SolarReportOptionsFlow, "config_entry", entry, raising=False)
    flow = flow_mod.Eg4SolarReportOptionsFlow()
    flow.async_show_form = lambda **kw: kw
    asyncio.run(flow.async_step_init({"temp_unit": "f"}))
    assert flow._opts == {"weekly_enabled": True, "temp_unit": "f"}


def test_loads_after_eg4_web_monitor():
    """Both add-ons share the pylxpweb library, and EG4 Web Monitor pins its version.

    Without this, Home Assistant can import the library here while it is still being replaced for
    EG4 Web Monitor. On 2026-12-25 that kept both add-ons from loading after an update.
    """
    manifest = json.loads((PKG_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert "eg4_web_monitor" in manifest["after_dependencies"]
    # It must stay optional: the report also works without EG4 Web Monitor
    assert "eg4_web_monitor" not in manifest["dependencies"]
