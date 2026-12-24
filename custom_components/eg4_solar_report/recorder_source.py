"""Build analyzer-compatible telemetry rows from Home Assistant Recorder history.

Reads ONLY public Home Assistant entity states (``hass.states``) and Recorder history
(``homeassistant.components.recorder.history.get_significant_states``) for entities
published by the EG4 Web Monitor integration (matched by inverter serial, matching
``ha_eg4.py``). Never touches another integration's ConfigEntry or private internals.

Pure-Python discovery and resampling helpers live at module level with no top-level
Home Assistant runtime imports so they can be unit-tested standalone like ``analyzer.py``.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from .analyzer import AnalyzerError

DEFAULT_INTERVAL_MIN = 5
MAX_STALE_MINUTES = 60

# Canonical analyzer XLS column -> candidate EG4 Web Monitor sensor entity_id suffixes (in priority order).
# Entity IDs follow EG4 Web Monitor's naming convention, keyed by inverter serial (e.g.
# sensor.eg4_flexboss21_1234567890_pv1_power).
COLUMN_SUFFIXES: dict[str, tuple[str, ...]] = {
    "Status": ("_status", "_operating_mode"),
    "vpv1": ("_pv1_voltage", "_pv_1_voltage"),
    "vpv2": ("_pv2_voltage", "_pv_2_voltage"),
    "vpv3": ("_pv3_voltage", "_pv_3_voltage"),
    "ppv1": ("_pv1_power", "_pv_1_power"),
    "ppv2": ("_pv2_power", "_pv_2_power"),
    "ppv3": ("_pv3_power", "_pv_3_power"),
    "vBat(V)": ("_battery_voltage",),
    "SOC(%)": ("_state_of_charge", "_battery_soc"),
    "SOH": ("_battery_bank_soh", "_state_of_health", "_battery_soh"),
    "pCharge": ("_charging_power", "_battery_charge_power"),
    "pDisCharge": ("_discharging_power", "_battery_discharge_power"),
    "vacr": ("_grid_voltage", "_grid_voltage_r", "_ac_voltage_r"),
    "fac": ("_grid_frequency",),
    "pinv": ("_inverter_power", "_output_power"),
    "prec": ("_rectifier_power", "_ac_charge_power"),
    "peps": ("_eps_power", "_backup_power"),
    "pToGrid": ("_grid_export_power", "_power_to_grid"),
    "pToUser": ("_grid_import_power", "_power_to_user"),
    "pLoad": ("_consumption_power", "_load_power", "_home_load_power"),
    "ePv1Day": ("_pv1_energy_today", "_yield_pv1_today"),
    "ePv2Day": ("_pv2_energy_today", "_yield_pv2_today"),
    "ePv3Day": ("_pv3_energy_today", "_yield_pv3_today"),
    "eInvDay": ("_inverter_energy_today", "_yield_today"),
    "eChgDay": ("_charged_today", "_battery_charge_today"),
    "eDisChgDay": ("_discharged_today", "_battery_discharge_today"),
    "eToGridDay": ("_grid_export_today", "_exported_today"),
    "eToUserDay": ("_grid_import_today", "_imported_today"),
    "eEpsDay": ("_eps_energy_today",),
    "tinner": ("_internal_temperature", "_inverter_temperature"),
    "tradiator1": ("_radiator_1_temperature", "_heatsink_temperature_1", "_radiator1_temperature"),
    "tradiator2": ("_radiator_2_temperature", "_heatsink_temperature_2", "_radiator2_temperature"),
    "tBat": ("_battery_temperature",),
    "maxDischgCurr": ("_battery_bank_max_discharge_current", "_max_discharge_current"),
    "maxChgCurr": ("_battery_bank_max_charge_current", "_max_charge_current"),
    "MaxCellVoltage": ("_battery_bank_max_cell_voltage", "_max_cell_voltage"),
    "MinCellVoltage": ("_battery_bank_min_cell_voltage", "_min_cell_voltage"),
    "MaxCellTemp": ("_battery_bank_max_cell_temperature", "_max_cell_temperature"),
    "MinCellTemp": ("_battery_bank_min_cell_temperature", "_min_cell_temperature"),
    "faultCode": ("_fault_code",),
    "warningCode": ("_warning_code",),
}

POWER_COLUMNS = frozenset({"ppv1", "ppv2", "ppv3", "pCharge", "pDisCharge", "pinv", "prec", "peps", "pToGrid", "pToUser", "pLoad"})
TEMP_COLUMNS = frozenset({"tinner", "tradiator1", "tradiator2", "tBat", "MaxCellTemp", "MinCellTemp"})
CELL_VOLTAGE_COLUMNS = frozenset({"MaxCellVoltage", "MinCellVoltage"})
TEXT_COLUMNS = frozenset({"Status", "faultCode", "warningCode"})
INVALID_STATES = frozenset({"", "unknown", "unavailable", "none"})


@dataclass(frozen=True)
class EntityMapping:
    """Resolved public HA sensor entity mapped to a canonical analyzer column."""

    column: str
    entity_id: str
    unit: str | None = None


def discover_entities(states: Iterable[Any], serial: str) -> dict[str, EntityMapping]:
    """Match public ``sensor.*`` states containing ``serial`` to canonical analyzer columns.

    ``states`` is any iterable of Home Assistant ``State``-like objects exposing
    ``entity_id`` and ``attributes`` (a mapping with optional ``unit_of_measurement``).
    """
    key = serial.strip().lower()
    if not key:
        return {}
    candidates: list[tuple[str, str | None]] = []
    for st in states:
        eid = getattr(st, "entity_id", "")
        if not eid or not eid.startswith("sensor."):
            continue
        eid_l = eid.lower()
        if key not in eid_l:
            continue
        attrs = getattr(st, "attributes", None) or {}
        unit = attrs.get("unit_of_measurement") if isinstance(attrs, Mapping) else None
        candidates.append((eid, str(unit) if unit is not None else None))

    resolved: dict[str, EntityMapping] = {}
    for col, suffixes in COLUMN_SUFFIXES.items():
        for suffix in suffixes:
            match = next(((eid, unit) for eid, unit in candidates if eid.lower().endswith(suffix)), None)
            if match is not None:
                resolved[col] = EntityMapping(column=col, entity_id=match[0], unit=match[1])
                break
    return resolved


def normalize_value(column: str, raw_state: str | None, unit: str | None = None) -> str | None:
    """Normalize a Home Assistant entity state into the string format expected by ``analyzer.py``."""
    if raw_state is None:
        return None
    text = str(raw_state).strip()
    if text.lower() in INVALID_STATES:
        return None
    if column in TEXT_COLUMNS:
        return text
    try:
        val = float(text.rstrip("%"))
    except ValueError:
        return None

    u = (unit or "").strip()
    if column in POWER_COLUMNS and u.lower() == "kw":
        val *= 1000.0
    elif column in TEMP_COLUMNS and u in ("°F", "F", "degF"):
        val = (val - 32.0) * 5.0 / 9.0
    elif column in CELL_VOLTAGE_COLUMNS and u.lower() == "mv":
        val /= 1000.0

    if column in ("SOC(%)", "SOH"):
        return f"{round(val, 2):g}%"
    return f"{round(val, 4):g}"


def resample_history(
    series_by_col: Mapping[str, list[tuple[datetime, str]]],
    start: date,
    end: date,
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MIN,
    max_stale_minutes: int = MAX_STALE_MINUTES,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Resample uneven Recorder state-change series onto a uniform local-time grid.

    Each entry in ``series_by_col[col]`` must be ``(local_naive_dt, normalized_value_str)``.
    Uses step-hold (last known state at or before each bucket) bounded by ``max_stale_minutes``
    so genuine Recorder outages still register as gaps rather than silently flat-lining.
    """
    if start > end:
        raise AnalyzerError(f"Invalid date range: {start} is after {end}.")

    sorted_series: dict[str, list[tuple[datetime, str]]] = {}
    for col, points in series_by_col.items():
        if points:
            sorted_series[col] = sorted(points, key=lambda item: item[0])

    if not sorted_series:
        raise AnalyzerError(
            f"No Home Assistant Recorder history found for {start}..{end}. "
            "Check that EG4 Web Monitor sensors are enabled and recorded in Recorder."
        )

    grid_start = datetime.combine(start, time(0, 0, 0))
    grid_end = datetime.combine(end, time(23, 59, 59))
    if now is not None and now < grid_end:
        grid_end = now

    step = timedelta(minutes=interval_minutes)
    max_stale = timedelta(minutes=max_stale_minutes)
    cursors: dict[str, int] = {col: 0 for col in sorted_series}
    rows: list[dict[str, Any]] = []

    t = grid_start
    while t <= grid_end:
        row: dict[str, Any] = {}
        for col, points in sorted_series.items():
            idx = cursors[col]
            n = len(points)
            while idx + 1 < n and points[idx + 1][0] <= t:
                idx += 1
            cursors[col] = idx
            pt_t, pt_val = points[idx]
            if pt_t <= t and (t - pt_t) <= max_stale:
                row[col] = pt_val
        if row:
            row["Time"] = t.strftime("%Y-%m-%d %H:%M:%S")
            row["_t"] = t
            rows.append(row)
        t += step

    if not rows:
        raise AnalyzerError(
            f"No Home Assistant Recorder samples found in {start}..{end}. "
            "Check Recorder retention (purge_keep_days) for your EG4 Web Monitor sensors."
        )
    return rows


async def async_fetch_rows(
    hass: Any,
    serial: str,
    start: date,
    end: date,
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MIN,
) -> list[dict[str, Any]]:
    """Query Home Assistant Recorder for public EG4 Web Monitor sensors and build analyzer rows."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.history import get_significant_states
    from homeassistant.util import dt as dt_util

    mappings = discover_entities(hass.states.async_all("sensor"), serial)
    if not mappings:
        raise AnalyzerError(
            f"No EG4 Web Monitor sensors found in Home Assistant for inverter {serial}. "
            "Install and configure the EG4 Web Monitor integration, or switch Data source back to Monitor Center export."
        )

    tz = dt_util.get_default_time_zone()
    local_start = datetime.combine(start, time(0, 0, 0), tzinfo=tz)
    local_end = datetime.combine(end, time(23, 59, 59), tzinfo=tz)
    now_local = dt_util.now()
    if now_local < local_end:
        local_end = now_local

    start_utc = dt_util.as_utc(local_start)
    end_utc = dt_util.as_utc(local_end)
    entity_ids = [m.entity_id for m in mappings.values()]

    history_map = await get_instance(hass).async_add_executor_job(
        get_significant_states,
        hass,
        start_utc,
        end_utc,
        entity_ids,
        None,
        True,  # include_start_time_state so midnight buckets have an initial value
        True,  # significant_changes_only
    )

    series_by_col: dict[str, list[tuple[datetime, str]]] = {}
    for col, mapping in mappings.items():
        states = history_map.get(mapping.entity_id) or []
        points: list[tuple[datetime, str]] = []
        for st in states:
            unit = st.attributes.get("unit_of_measurement") if isinstance(st.attributes, Mapping) else mapping.unit
            norm = normalize_value(col, st.state, unit or mapping.unit)
            if norm is None:
                continue
            ts = dt_util.as_local(st.last_updated).replace(tzinfo=None)
            points.append((ts, norm))
        if points:
            series_by_col[col] = points

    return resample_history(
        series_by_col,
        start,
        end,
        interval_minutes=interval_minutes,
        now=now_local.replace(tzinfo=None),
    )
