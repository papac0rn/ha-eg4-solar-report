from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import gridprot
from .const import (
    CONF_BASE_URL,
    CONF_INVERTERS,
    CONF_PASSWORD,
    CONF_PLANT_ID,
    CONF_PLANT_NAME,
    CONF_USERNAME,
    CONF_UTILITY_NAME,
    DATA_SOURCE_EXPORT,
    OPT_DATA_SOURCE,
)
from .coordinator import ReportManager

TO_REDACT = {
    CONF_BASE_URL,
    CONF_INVERTERS,
    CONF_PASSWORD,
    CONF_PLANT_ID,
    CONF_PLANT_NAME,
    CONF_USERNAME,
    CONF_UTILITY_NAME,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry[ReportManager]
) -> dict[str, Any]:
    manager: ReportManager = entry.runtime_data
    report = manager.report or {}
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "state": {
            "verdict": manager.state,
            "error": manager.error,
            "data_source": entry.options.get(OPT_DATA_SOURCE, DATA_SOURCE_EXPORT),
            "period": manager.period,
            "end_date": manager.end_date.isoformat(),
            "last_generated": manager.last_generated.isoformat() if manager.last_generated else None,
        },
        "grid_protection": {
            "raw": manager.grid_protection_raw,
            "interpreted": gridprot.interpret(
                manager.grid_protection_raw, float(entry.data.get("nominal_voltage") or 240)
            ),
        },
        "report": {
            "range": report.get("range"),
            "counts": report.get("counts"),
            "inverters": report.get("inverters"),
            # That note holds the end of each serial number, and these files get posted in public issues
            "findings": [f for f in report.get("findings", []) if f.get("id") != "note_parallel"],
        },
    }
