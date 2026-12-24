"""Build analyzer-compatible telemetry rows from Home Assistant Recorder history.

Reads ONLY public Home Assistant entity states (``hass.states``) and Recorder history for the entities the EG4 Web
Monitor integration publishes, matched by inverter serial like ``ha_eg4.py``. It never touches another
integration's ConfigEntry or internals, and it makes no EG4 requests of its own.

How Recorder data differs from the Monitor Center export, and what this module does about it:

- Recorder stores a value only when it CHANGES. A battery sitting at 100 % for six hours has no new samples, so a
  value is held until the next change or until the entity becomes unavailable. A real logging gap is a stretch where
  none of the inverter's sensors changed (grid voltage alone moves on nearly every poll).
- Today's energy counters still show yesterday's total for the first poll after midnight, so a value carried over
  midnight is ignored.
- EG4 Web Monitor has no per-MPPT daily energy on most inverters. It is integrated from each MPPT's power and scaled
  to the inverter's own daily PV total when that sensor exists.

Everything except ``async_fetch_rows`` is plain Python, so it can be unit-tested without Home Assistant.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from .analyzer import AnalyzerError

DEFAULT_INTERVAL_MIN = 5
# No change on any sensor for this long means nothing was being recorded
MAX_SILENCE_MIN = 20
# The inverter's clock can lag Home Assistant's, so its counters may reset a little after midnight
RESET_WINDOW_MIN = 30

# Export column -> EG4 Web Monitor sensor names (the part of the entity id after the serial), best first.
# Checked against a FlexBOSS21 on EG4 Web Monitor 3.5.1 by comparing a day of history with the .xls export.
# Underscores are ignored when matching, because versions differ (radiator1_temperature / radiator_1_temperature).
COLUMN_SENSORS: dict[str, tuple[str, ...]] = {
    "Status": ("operating_state", "status_text"),
    "vpv1": ("pv1_voltage",),
    "vpv2": ("pv2_voltage",),
    "vpv3": ("pv3_voltage",),
    "ppv1": ("pv1_power",),
    "ppv2": ("pv2_power",),
    "ppv3": ("pv3_power",),
    "vBat(V)": ("battery_voltage", "battery_bank_voltage"),
    "SOC(%)": ("state_of_charge", "battery_bank_soc"),
    "SOH": ("battery_bank_min_soh", "state_of_health"),
    "vacr": ("grid_voltage", "grid_voltage_r"),
    "fac": ("grid_frequency",),
    # ac_power is the inverter's output (pinv). output_power is the house load, so it must not be used here.
    "pinv": ("ac_power",),
    "prec": ("rectifier_power",),
    "peps": ("eps_power",),
    "pToGrid": ("grid_export_power",),
    "pToUser": ("grid_import_power",),
    "pLoad": ("consumption_power", "total_load_power"),
    "epsVoltL1N": ("eps_voltage_l1",),
    "epsVoltL2N": ("eps_voltage_l2",),
    "ePv1Day": ("pv1_yield",),
    "ePv2Day": ("pv2_yield",),
    "ePv3Day": ("pv3_yield",),
    "eInvDay": ("inverter_energy",),
    "eChgDay": ("charging",),
    "eDisChgDay": ("discharging",),
    "eToGridDay": ("grid_export",),
    "eToUserDay": ("grid_import",),
    "eEpsDay": ("eps_energy",),
    "ePv1All": ("pv1_yield_lifetime",),
    "ePv2All": ("pv2_yield_lifetime",),
    "ePv3All": ("pv3_yield_lifetime",),
    "eChgAll": ("charging_lifetime",),
    "tinner": ("internal_temperature",),
    "tradiator1": ("radiator1_temperature",),
    "tradiator2": ("radiator2_temperature",),
    "maxDischgCurr": ("battery_bank_bms_discharge_current_limit",),
    "maxChgCurr": ("battery_bank_bms_charge_current_limit",),
    "MinCellVoltage": ("battery_bank_min_cell_voltage",),
    "MaxCellTemp": ("battery_bank_max_cell_temperature", "battery_bank_max_cell_temp"),
    "MinCellTemp": ("battery_bank_min_cell_temperature", "battery_bank_min_cell_temp"),
    "faultCode": ("fault_code",),
    "warningCode": ("warning_code",),
}
# Sensors that feed a column indirectly
BATTERY_POWER = "_battery_power"  # signed: positive while charging
CELL_SPREAD = "_cell_spread"
PV_TODAY = "_pv_today"
HELPER_SENSORS: dict[str, tuple[str, ...]] = {
    BATTERY_POWER: ("battery_power",),
    CELL_SPREAD: ("battery_bank_max_cell_voltage_delta", "battery_bank_cell_voltage_delta_max"),
    PV_TODAY: ("yield",),
}

POWER_COLUMNS = frozenset({"ppv1", "ppv2", "ppv3", "pinv", "prec", "peps", "pToGrid", "pToUser", "pLoad", BATTERY_POWER})
TEMP_COLUMNS = frozenset({"tinner", "tradiator1", "tradiator2", "MaxCellTemp", "MinCellTemp"})
CELL_VOLTAGE_COLUMNS = frozenset({"MinCellVoltage", CELL_SPREAD})
TEXT_COLUMNS = frozenset({"Status"})
CODE_COLUMNS = frozenset({"faultCode", "warningCode"})
DAY_COUNTERS = frozenset({"ePv1Day", "ePv2Day", "ePv3Day", "eInvDay", "eChgDay", "eDisChgDay", "eToGridDay",
                          "eToUserDay", "eEpsDay", PV_TODAY})
ENERGY_COLUMNS = DAY_COUNTERS | {"ePv1All", "ePv2All", "ePv3All", "eChgAll"}
# Daily energy with no counter of its own -> the power it can be integrated from
INTEGRATE_FROM = {"ePv1Day": "ppv1", "ePv2Day": "ppv2", "ePv3Day": "ppv3", "eInvDay": "pinv", "eToGridDay": "pToGrid",
                  "eToUserDay": "pToUser", "eChgDay": "pCharge", "eDisChgDay": "pDisCharge", "eEpsDay": "peps",
                  "eRecDay": "prec"}
# Without these a report would show made-up zeros, so it stops and names what is missing
REQUIRED_COLUMNS = {"vacr": "Grid voltage", "SOC(%)": "State of charge", "ppv1": "PV1 power", "pinv": "AC power",
                    "pToUser": "Grid import power", "pToGrid": "Grid export power"}
# What a 12000XP or 6000XP can do without: it can't sell, and may have no utility connection at all
OFF_GRID_OPTIONAL = frozenset({"vacr", "pToGrid"})
INVALID_STATES = frozenset({"", "unknown", "unavailable", "none"})

Point = tuple[datetime, Any]


@dataclass(frozen=True)
class EntityMapping:
    """A public sensor entity matched to an export column."""

    column: str
    entity_id: str
    unit: str | None = None


def _plain(name: str) -> str:
    return name.replace("_", "").lower()


def discover_entities(states: Iterable[Any], serial: str) -> dict[str, EntityMapping]:
    """Match ``sensor.*<serial>_<name>`` entities to export columns, on the exact name after the serial."""
    key = serial.strip().lower()
    if not key:
        return {}
    by_name: dict[str, tuple[str, str | None]] = {}
    for st in states:
        eid = getattr(st, "entity_id", "") or ""
        if not eid.startswith("sensor.") or f"{key}_" not in eid.lower():
            continue
        name = eid.lower().rsplit(f"{key}_", 1)[1]
        unit = (getattr(st, "attributes", None) or {}).get("unit_of_measurement")
        by_name.setdefault(_plain(name), (eid, str(unit) if unit is not None else None))

    found: dict[str, EntityMapping] = {}
    for col, names in {**COLUMN_SENSORS, **HELPER_SENSORS}.items():
        for name in names:
            if match := by_name.get(_plain(name)):
                found[col] = EntityMapping(col, match[0], match[1])
                break
    return found


def normalize_value(column: str, raw_state: str | None, unit: str | None = None) -> Any:
    """A state in the unit the analyzer expects (W, °C, V, kWh, % and hex codes), or None if there is no reading."""
    text = str(raw_state if raw_state is not None else "").strip()
    if text.lower() in INVALID_STATES:
        return None
    if column in TEXT_COLUMNS:
        return text
    if column in CODE_COLUMNS:
        try:
            return int(text, 16) if text.lower().startswith("0x") else int(float(text))
        except ValueError:
            return None
    try:
        val = float(text.rstrip("%"))
    except ValueError:
        return None
    u = (unit or "").strip().lower()
    if column in POWER_COLUMNS and u == "kw":
        val *= 1000.0
    elif column in ENERGY_COLUMNS and u in ("wh", "mwh"):
        val *= 0.001 if u == "wh" else 1000.0
    elif column in TEMP_COLUMNS and u in ("°f", "f", "degf"):
        val = (val - 32.0) * 5.0 / 9.0
    elif column in CELL_VOLTAGE_COLUMNS and u == "mv":
        val /= 1000.0
    return round(val, 4)


class _Series:
    """One sensor's readings: each holds until the next one, and a None marks where the sensor stopped reporting."""

    def __init__(self, points: Iterable[Point]) -> None:
        pts = sorted(points, key=lambda p: p[0])
        self.t = [p[0] for p in pts]
        self.v = [p[1] for p in pts]

    def at(self, t: datetime) -> Any:
        i = bisect_right(self.t, t)
        return self.v[i - 1] if i else None

    def between(self, a: datetime, b: datetime) -> list[Any]:
        """Readings in (a, b]."""
        return [v for v in self.v[bisect_right(self.t, a):bisect_right(self.t, b)] if v is not None]

    def has_values(self) -> bool:
        return any(v is not None for v in self.v)

    def mapped(self, fn: Any) -> "_Series":
        return _Series((t, None if v is None else fn(v)) for t, v in zip(self.t, self.v))


def _without_carryover(series: _Series, days: Iterable[date]) -> _Series:
    """Drop yesterday's total from the start of each day, up to the point where the counter resets."""
    out: list[Point] = []
    for day in days:
        midnight = datetime.combine(day, time())
        nxt = midnight + timedelta(days=1)
        carried = series.at(midnight)
        pts = [(t, v) for t, v in zip(series.t, series.v) if midnight < t < nxt]
        if carried:
            reset = next((i for i, (_t, v) in enumerate(pts) if v is not None and v < carried), None)
            if reset is not None:
                pts = pts[reset:]
            else:
                # Never dropped: anything right after midnight is still yesterday's count
                pts = [p for p in pts if p[0] - midnight > timedelta(minutes=RESET_WINDOW_MIN)]
            out.append((midnight, None))
        elif carried == 0:
            out.append((midnight, carried))
        else:
            out.append((midnight, None))
        out.extend(pts)
    return _Series(out)


def _integrate(power_w: _Series, alive: list[datetime], day: date, until: datetime) -> _Series:
    """Running kWh for one day from a power series, without counting stretches where nothing was recorded."""
    a, b = datetime.combine(day, time()), min(datetime.combine(day + timedelta(days=1), time()), until)
    pts = [(a, power_w.at(a))] + [(t, v) for t, v in zip(power_w.t, power_w.v) if a < t < b]
    out: list[Point] = [(a, 0.0)]
    total = 0.0
    silence = timedelta(minutes=MAX_SILENCE_MIN)
    for i, (t, v) in enumerate(pts):
        end = pts[i + 1][0] if i + 1 < len(pts) else b
        if v:
            j = bisect_left(alive, end)
            held_to = min(end, (alive[j - 1] if j else t) + silence)
            hours = max((held_to - t).total_seconds(), 0) / 3600
            total += v * hours / 1000
        out.append((end, total))
    return _Series(out)


def build_rows(
    mappings: Mapping[str, EntityMapping],
    history: Mapping[str, Iterable[tuple[datetime, str | None]]],
    start: date,
    end: date,
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MIN,
    now: datetime | None = None,
    off_grid_volts: float | None = None,
) -> list[dict[str, Any]]:
    """Turn ``{entity_id: [(local naive time, state), ...]}`` into evenly spaced rows named like the export."""
    if start > end:
        raise AnalyzerError(f"Invalid date range: {start} is after {end}.")
    s: dict[str, _Series] = {}
    heard: set[datetime] = set()
    first_midnight = datetime.combine(start, time())
    for col, m in mappings.items():
        pts = [(t, normalize_value(col, state, m.unit)) for t, state in history.get(m.entity_id) or ()]
        series = _Series(pts)
        if series.has_values():
            s[col] = series
            # The state carried into the range isn't proof that anything was recorded in it
            heard.update(t for t, v in pts if v is not None and t > first_midnight)
    if not heard:
        raise AnalyzerError(
            f"Home Assistant has no recorded EG4 Web Monitor history for {start} to {end}. "
            "Check that Recorder keeps those days and doesn't exclude these sensors."
        )
    # Set for a 12000XP or 6000XP: the voltage above which the grid counts as live
    optional = set(OFF_GRID_OPTIONAL) if off_grid_volts is not None else set()
    if off_grid_volts is not None and not ("vacr" in s and any((v or 0) > off_grid_volts for v in s["vacr"].v)):
        optional.add("pToUser")
    if missing := [label for col, label in REQUIRED_COLUMNS.items() if col not in s and col not in optional]:
        raise AnalyzerError(
            f"Home Assistant has no recorded history for: {', '.join(missing)}. Enable these EG4 Web Monitor sensors "
            "and keep them in Recorder, or switch Data source back to Monitor Center export."
        )

    alive = sorted(heard)
    until = datetime.combine(end + timedelta(days=1), time())
    if now is not None:
        until = min(until, now)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    days = [d for d in days if datetime.combine(d, time()) < until]

    if battery := s.pop(BATTERY_POWER, None):
        s["pCharge"] = battery.mapped(lambda v: max(v, 0.0))
        s["pDisCharge"] = battery.mapped(lambda v: max(-v, 0.0))
    for col in DAY_COUNTERS & s.keys():
        s[col] = _without_carryover(s[col], days)
    spread, pv_today = s.pop(CELL_SPREAD, None), s.pop(PV_TODAY, None)

    # Daily energy that has no counter: integrate the power
    integrated: dict[str, dict[date, _Series]] = {
        col: {d: _integrate(s[src], alive, d, until) for d in days}
        for col, src in INTEGRATE_FROM.items() if col not in s and src in s
    }
    pv_cols = [c for c in ("ePv1Day", "ePv2Day", "ePv3Day") if c in integrated]
    if pv_today and pv_cols and not any(c in s for c in ("ePv1Day", "ePv2Day", "ePv3Day")):
        for d in days:
            a, b = datetime.combine(d, time()), datetime.combine(d + timedelta(days=1), time())
            counted = max(pv_today.between(a, b), default=0.0)
            summed = sum(integrated[c][d].v[-1] for c in pv_cols)
            if counted > 0 and summed > 0:
                for c in pv_cols:
                    integrated[c][d] = integrated[c][d].mapped(lambda v, k=counted / summed: v * k)

    step, silence = timedelta(minutes=interval_minutes), timedelta(minutes=MAX_SILENCE_MIN)
    rows: list[dict[str, Any]] = []
    t = first_midnight
    while t < until:
        i = bisect_right(alive, t)
        # The first minutes of the range have no change before them; one soon after midnight covers them
        fresh = t - alive[i - 1] <= silence if i else alive[0] - first_midnight <= silence
        if fresh:
            row: dict[str, Any] = {}
            for col, series in s.items():
                if col in CODE_COLUMNS:
                    # Short warnings fall between samples, so keep every bit seen since the last one
                    seen = [v for v in (series.at(t), *series.between(t - step, t)) if v is not None]
                    if seen:
                        bits = 0
                        for v in seen:
                            bits |= v
                        row[col] = f"0x{bits:X}"
                else:
                    row[col] = series.at(t)
            for col, per_day in integrated.items():
                row[col] = round(per_day[t.date()].at(t) or 0.0, 3)
            low, gap = row.get("MinCellVoltage"), spread.at(t) if spread else None
            row["MaxCellVoltage"] = round(low + gap, 4) if low is not None and gap is not None else None
            row = {k: v for k, v in row.items() if v is not None}
            row["Time"], row["_t"] = t.strftime("%Y-%m-%d %H:%M:%S"), t
            rows.append(row)
        t += step
    if not rows:
        raise AnalyzerError(f"Home Assistant has no recorded EG4 Web Monitor samples for {start} to {end}.")
    return rows


async def async_fetch_rows(
    hass: Any, serial: str, start: date, end: date, off_grid_volts: float | None = None
) -> list[dict[str, Any]]:
    """Read the inverter's sensor history from Recorder and build analyzer rows."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.history import get_significant_states
    from homeassistant.util import dt as dt_util

    if "recorder" not in hass.config.components:
        raise AnalyzerError(
            "Home Assistant's Recorder isn't running. Turn it on, or switch Data source back to Monitor Center export."
        )
    mappings = discover_entities(hass.states.async_all("sensor"), serial)
    if not mappings:
        raise AnalyzerError(
            "No EG4 Web Monitor sensors were found for this inverter. Set up that integration, or switch Data source "
            "back to Monitor Center export."
        )

    tz = dt_util.get_default_time_zone()
    now = dt_util.now()
    begin = datetime.combine(start, time(), tzinfo=tz)
    finish = min(datetime.combine(end + timedelta(days=1), time(), tzinfo=tz), now)

    def _load() -> list[dict[str, Any]]:
        # Positional: include the state at the start, significant changes only, not minimal, no attributes
        found = get_significant_states(
            hass, dt_util.as_utc(begin), dt_util.as_utc(finish), [m.entity_id for m in mappings.values()],
            None, True, True, False, True,
        )
        history = {
            eid: [(st.last_updated.astimezone(tz).replace(tzinfo=None), st.state) for st in states]
            for eid, states in found.items()
        }
        return build_rows(mappings, history, start, end, now=now.replace(tzinfo=None), off_grid_volts=off_grid_volts)

    return await get_instance(hass).async_add_executor_job(_load)
