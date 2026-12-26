from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DOMAIN = "eg4_solar_report"

DEFAULT_NAME = "EG4 Solar Report"

# Monitor Center servers (EG4 runs on the Luxpower WManage platform)
SERVERS = {
    "us_eg4": "https://monitor.eg4electronics.com",
    "us_lux": "https://us.luxpowertek.com",
    "eu_lux": "https://eu.luxpowertek.com",
}
DEFAULT_SERVER = "us_eg4"

EG4_WEB_MONITOR_DOMAIN = "eg4_web_monitor"


def base_url_for(data) -> str:
    return data.get(CONF_BASE_URL) or SERVERS[data.get(CONF_SERVER, DEFAULT_SERVER)]

# Config entry data
CONF_SERVER = "server"
CONF_BASE_URL = "base_url"  # only in entries made by 0.1.11 or earlier; still honoured
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_PLANT_ID = "plant_id"
CONF_PLANT_NAME = "plant_name"
CONF_INVERTERS = "inverters"
CONF_SYSTEM_TYPE = "system_type"
CONF_PARALLEL_COUNT = "parallel_count"
CONF_SHARED_BATTERY = "shared_battery"  # parallel inverters on one battery bank (assumed when not asked)
CONF_GRIDBOSS = "gridboss"
CONF_BATTERY_KWH = "battery_kwh"
CONF_PACK_COUNT = "pack_count"
CONF_PACK_DISCHARGE_A = "pack_discharge_a"
CONF_CELL_V_MAX = "cell_v_max"
CONF_ARRAY_NAMES = "array_names"
CONF_MPPT_LIMITS_A = "mppt_limits_a"
CONF_STRINGS = "strings_per_input"
CONF_PV_INPUTS = "pv_inputs"  # one {array_names, strings_per_input} per inverter, in the order of CONF_INVERTERS
CONF_PV_MAX_V = "pv_max_v"
CONF_OUTPUT_CEILING_KW = "output_ceiling_kw"
CONF_IMPORT_RATE = "import_rate"
CONF_EXPORT_CREDIT = "export_credit"
CONF_TIME_OF_USE = "time_of_use"  # on = the import rate is only for the hours not in the list below
CONF_TOU_RATES = "tou_rates"  # [{name, price, start, end, days, months, credit}], first match counts
CONF_TOU_HOLIDAYS = "tou_holidays"
CONF_TOU_OBSERVED = "tou_observed"
MAX_PRICE = 5  # $/kWh; anything above was typed in cents
CONF_NOMINAL_VOLTAGE = "nominal_voltage"
CONF_HV_WATCH = "hv_watch"
CONF_HV_ACT = "hv_act"
CONF_SERVICE_CHARGE = "service_charge"
CONF_UTILITY_NAME = "utility_name"

SYSTEM_TYPES = ["FlexBOSS21", "FlexBOSS18", "18kPV", "12kPV", "12000XP", "6000XP", "Other"]

DEFAULT_BATTERY_KWH = 0  # 0 = infer from the log
DEFAULT_PACK_COUNT = 4
DEFAULT_PACK_DISCHARGE_A = 200  # BMS discharge limit per pack; 4 packs = 800 A
DEFAULT_CELL_V_MAX = 3.65  # LiFePO4
DEFAULT_ARRAY_NAMES = "Array 1"
MAX_INPUTS = 3  # MPPT inputs an EG4 inverter logs

# Inverter limits by system type, used to pre-fill setup. 0 or empty = unknown, so that check is skipped
SYSTEM_PROFILES = {
    "FlexBOSS21": {"mppt_limits_a": "26,26,15", "pv_max_v": 600, "output_ceiling_kw": 16},
    "FlexBOSS18": {"mppt_limits_a": "26,26", "pv_max_v": 600, "output_ceiling_kw": 13},
    "12000XP": {"mppt_limits_a": "35,35", "pv_max_v": 480, "output_ceiling_kw": 12},
}
# Other names EG4 gives the off-grid models
MODEL_ALIASES = {"snaus12k": "12000XP", "snaus15k": "12000XP", "12kxp": "12000XP", "15kxp": "12000XP", "6kxp": "6000XP"}
EMPTY_PROFILE = {"mppt_limits_a": "", "pv_max_v": 0, "output_ceiling_kw": 0}
DEFAULT_NOMINAL_VOLTAGE = 240
DEFAULT_HV_WATCH = 0  # 0 = automatic: 4 V under the trip
HV_WATCH_MARGIN_V = 4
ASSUMED_TRIP_V = 264  # IEEE 1547 Cat II OV1 (1.10 pu) when the inverter's own setting can't be read
ANSI_SERVICE_LIMIT_V = 254  # ANSI C84.1 Range B upper edge on 240 V; informational only
DEFAULT_HV_ACT = 0  # 0 = automatic: the inverter's lowest enabled over-voltage stage

# Options
OPT_WEEKLY_ENABLED = "weekly_enabled"
OPT_WEEKLY_DAY = "weekly_day"
OPT_WEEKLY_TIME = "weekly_time"
OPT_OUTAGE_ENABLED = "outage_enabled"
OPT_OUTAGE_ENTITY = "outage_entity"
OPT_OUTAGE_DELAY = "outage_delay_minutes"
OPT_NOTIFY_SERVICE = "notify_service"
NOTIFY_NONE = "none"
OPT_NOTIFY_SEVERITIES = "notify_severities"
OPT_KNOWN_ISSUES = "known_issues"
OPT_FLOOR_ENTITY = "floor_entity"  # optional: an entity holding the normal on-grid floor %
OPT_REPORT_LOCATION = "report_location"  # "new", "none", or a dashboard url_path ("lovelace" = Overview)
OPT_DATA_SOURCE = "data_source"  # "export" (Monitor Center .xls) or "recorder" (local HA Recorder)
DATA_SOURCE_EXPORT = "export"
DATA_SOURCE_RECORDER = "recorder"
DATA_SOURCES = [DATA_SOURCE_EXPORT, DATA_SOURCE_RECORDER]

# Temperature thresholds (°C): sensor class -> (watch, act). No published FlexBOSS heatsink derate point was found
# (EG4 docs, pylxpweb); 95/105 leaves room above a 93 °C summer peak that was normal. Editable in options.
TEMP_THRESHOLDS = {
    "heatsink": (95, 105),
    "internal": (70, 80),
    "battery": (45, 55),
    "cell": (45, 55),
}
OPT_TEMP_UNIT = "temp_unit"  # "f" or "c"; defaults to the Home Assistant unit system

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_WEEKLY_DAY = "sun"
DEFAULT_WEEKLY_TIME = "21:00:00"
DEFAULT_OUTAGE_DELAY = 45

# Report periods
PERIOD_TODAY = "Today"
PERIOD_7_DAYS = "7 days"
PERIODS = [PERIOD_TODAY, PERIOD_7_DAYS]

# Finding severities, mildest first
SEVERITY_OK = "ok"
SEVERITY_INFO = "info"
SEVERITY_WATCH = "watch"
SEVERITY_ACT = "act"
SEVERITIES = [SEVERITY_OK, SEVERITY_INFO, SEVERITY_WATCH, SEVERITY_ACT]

# Report sensor states
VERDICT_HEALTHY = "healthy"
VERDICT_WATCH = "watch"
VERDICT_ACT = "act"
VERDICT_ERROR = "error"

EVENT_REPORT_GENERATED = "eg4_solar_report_generated"
SERVICE_GENERATE = "generate"


def option_or_data(opts: Mapping[str, Any], data: Mapping[str, Any], key: str) -> Any:
    """An option, even 0 (automatic), wins over the value saved at setup."""
    return opts[key] if opts.get(key) is not None else data.get(key)


def pv_inputs_for(data, opts=None) -> list[dict[str, Any]]:
    """Per inverter: input names, strings and current limits per input, and the pack count where it was asked.

    Older setups have one list of names and limits, which then stands for every inverter.
    """
    stored = (opts or {}).get(CONF_PV_INPUTS) or data.get(CONF_PV_INPUTS) or []
    names = [n.strip() for n in (data.get(CONF_ARRAY_NAMES) or "").split(",") if n.strip()]
    limits = [float(v) for v in (data.get(CONF_MPPT_LIMITS_A) or "").split(",") if v.strip()]
    out = []
    for k in range(max(len(data.get(CONF_INVERTERS) or []), 1)):
        own = stored[k] if k < len(stored) else {}
        own_names = list(own.get(CONF_ARRAY_NAMES) or names)
        # The one list of limits only fits an inverter with as many inputs
        shared_limits = limits if len(limits) == len(own_names) or not own else []
        out.append({
            CONF_ARRAY_NAMES: own_names,
            CONF_STRINGS: [int(n) for n in own.get(CONF_STRINGS) or []],
            CONF_MPPT_LIMITS_A: list(own.get(CONF_MPPT_LIMITS_A, shared_limits)),
            CONF_PACK_COUNT: int(own.get(CONF_PACK_COUNT) or 0) or None,
        })
    return out
