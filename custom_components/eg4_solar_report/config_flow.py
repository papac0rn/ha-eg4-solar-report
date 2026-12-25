from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from . import ha_eg4
from .api import Eg4AuthError, Eg4Error, Eg4MonitorClient
from .button import TARGET_NEW, TARGET_NONE, dashboard_choices
from .const import (
    CONF_ARRAY_NAMES,
    CONF_PV_INPUTS,
    CONF_STRINGS,
    CONF_BATTERY_KWH,
    CONF_CELL_V_MAX,
    CONF_EXPORT_CREDIT,
    CONF_GRIDBOSS,
    CONF_HV_ACT,
    CONF_HV_WATCH,
    CONF_IMPORT_RATE,
    CONF_INVERTERS,
    CONF_MPPT_LIMITS_A,
    CONF_NOMINAL_VOLTAGE,
    CONF_OUTPUT_CEILING_KW,
    CONF_PACK_COUNT,
    CONF_PACK_DISCHARGE_A,
    CONF_PARALLEL_COUNT,
    CONF_PASSWORD,
    CONF_PLANT_ID,
    CONF_PLANT_NAME,
    CONF_PV_MAX_V,
    CONF_SERVER,
    CONF_SERVICE_CHARGE,
    CONF_SHARED_BATTERY,
    CONF_SYSTEM_TYPE,
    CONF_USERNAME,
    CONF_UTILITY_NAME,
    DEFAULT_ARRAY_NAMES,
    DEFAULT_BATTERY_KWH,
    DEFAULT_CELL_V_MAX,
    DEFAULT_HV_ACT,
    DEFAULT_HV_WATCH,
    DEFAULT_NOMINAL_VOLTAGE,
    DEFAULT_OUTAGE_DELAY,
    DEFAULT_PACK_COUNT,
    DEFAULT_PACK_DISCHARGE_A,
    DEFAULT_SERVER,
    DEFAULT_WEEKLY_DAY,
    DEFAULT_WEEKLY_TIME,
    DOMAIN,
    EMPTY_PROFILE,
    MODEL_ALIASES,
    DATA_SOURCE_EXPORT,
    DATA_SOURCE_RECORDER,
    DATA_SOURCES,
    OPT_DATA_SOURCE,
    OPT_KNOWN_ISSUES,
    OPT_FLOOR_ENTITY,
    OPT_REPORT_LOCATION,
    NOTIFY_NONE,
    OPT_NOTIFY_SERVICE,
    OPT_NOTIFY_SEVERITIES,
    OPT_OUTAGE_DELAY,
    OPT_OUTAGE_ENABLED,
    OPT_OUTAGE_ENTITY,
    OPT_WEEKLY_DAY,
    OPT_WEEKLY_ENABLED,
    OPT_WEEKLY_TIME,
    SERVERS,
    base_url_for,
    pv_inputs_for,
    SEVERITY_ACT,
    SEVERITY_INFO,
    SEVERITY_WATCH,
    SYSTEM_PROFILES,
    SYSTEM_TYPES,
    TEMP_THRESHOLDS,
    OPT_TEMP_UNIT,
    WEEKDAYS,
)

_LOGGER = logging.getLogger(__name__)


def _number(min_v: float, max_v: float, step: float | str, unit: str | None = None) -> NumberSelector:
    config = NumberSelectorConfig(min=min_v, max=max_v, step=step, mode=NumberSelectorMode.BOX)
    # The selector rejects unit_of_measurement=None, so only pass a real unit
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _location_selector(hass) -> SelectSelector:
    options = [SelectOptionDict(value=TARGET_NEW, label="A new Solar Report dashboard in the sidebar")]
    options += [SelectOptionDict(value=value, label=label) for value, label in dashboard_choices(hass)]
    options.append(SelectOptionDict(value=TARGET_NONE, label="Don't add it to a dashboard"))
    return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST))


def _split_csv(value: str) -> list[str]:
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def _is_number(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return True


def _read_inputs(user_input: dict[str, Any]) -> tuple[dict[str, list], dict[str, str]]:
    """One inverter's solar inputs as typed, plus any form errors."""
    names = _split_csv(user_input[CONF_ARRAY_NAMES])
    strings = _split_csv(user_input.get(CONF_STRINGS, ""))
    errors = {}
    if not names:
        errors[CONF_ARRAY_NAMES] = "no_arrays"
    elif strings and (len(strings) != len(names) or not all(s.isdecimal() and 1 <= int(s) <= 20 for s in strings)):
        errors[CONF_STRINGS] = "bad_strings"
    return {CONF_ARRAY_NAMES: names, CONF_STRINGS: [] if errors else [int(s) for s in strings]}, errors


def _inputs_schema(names: str, strings: str) -> dict[Any, Any]:
    return {
        vol.Required(CONF_ARRAY_NAMES, default=names): str,
        vol.Optional(CONF_STRINGS, description={"suggested_value": strings}): str,
    }


def _which_inverter(serials: list[str], k: int) -> str:
    if len(serials) < 2:
        return "your inverter"
    return f"Inverter {k + 1} of {len(serials)}, the one ending in {serials[k][-4:]}"


def _notify_value(value: str | None) -> str:
    """The stored choice as the list spells it (it used to be typed by hand, with or without the prefix)."""
    value = (value or "").strip()
    if not value or value == NOTIFY_NONE:
        return NOTIFY_NONE
    return value if value.startswith("notify.") else f"notify.{value}"


def _notify_selector(hass, current: str) -> SelectSelector:
    """Every way this Home Assistant can send a notification, plus the current choice if it is missing right now."""
    labels = {}
    for service in hass.services.async_services().get("notify", {}):
        if service != "send_message":
            name = service.removeprefix("mobile_app_").replace("_", " ").capitalize()
            labels[f"notify.{service}"] = f"{name} (notify.{service})"
    for state in hass.states.async_all("notify"):
        labels.setdefault(state.entity_id, f"{state.name} ({state.entity_id})")
    if current != NOTIFY_NONE:
        labels.setdefault(current, f"{current} (not found right now)")
    options = [SelectOptionDict(value=NOTIFY_NONE, label="No notifications")]
    options += [SelectOptionDict(value=v, label=t) for v, t in sorted(labels.items(), key=lambda x: x[1].lower())]
    return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN))


def _guess_system_type(model: str) -> str:
    compact = model.replace(" ", "").replace("-", "").lower()
    for stype in SYSTEM_TYPES[:-1]:
        if stype.lower() in compact:
            return stype
    return next((stype for alias, stype in MODEL_ALIASES.items() if alias in compact), "Other")


class Eg4SolarReportConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._client: Eg4MonitorClient | None = None
        self._plants: list[dict[str, Any]] = []
        self._inverters: list[dict[str, Any]] = []
        self._battery: dict[str, Any] | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Step 1: use the inverters EG4 Web Monitor already has, or sign in to the Monitor Center."""
        if ha_eg4.inverters(self.hass):
            return self.async_show_menu(step_id="user", menu_options=["web_monitor", "manual"])
        return await self.async_step_manual(user_input)

    async def async_step_web_monitor(self, user_input: dict[str, Any] | None = None):
        """No EG4 login: the inverters come from EG4 Web Monitor and reports from Home Assistant history."""
        used = {s for entry in self._async_current_entries() for s in entry.data.get(CONF_INVERTERS, [])}
        self._inverters = [i for i in ha_eg4.inverters(self.hass) if i["serial"] not in used]
        if not self._inverters:
            return self.async_abort(reason="already_configured")
        plant_id = f"web_monitor_{self._inverters[0]['serial']}"
        await self.async_set_unique_id(plant_id)
        self._abort_if_unique_id_configured()
        self._data.update({CONF_PLANT_ID: plant_id, CONF_PLANT_NAME: "EG4 system"})
        return await self.async_step_system()

    async def _async_try_account(self, account: dict[str, Any]) -> str | None:
        """Sign in and list stations; returns an error key, or None when it worked."""
        client = Eg4MonitorClient(
            async_create_clientsession(self.hass),
            base_url_for(account),
            account[CONF_USERNAME],
            account[CONF_PASSWORD],
        )
        try:
            await client.async_login()
            self._plants = await client.async_get_plants()
        except Eg4AuthError as err:
            _LOGGER.warning("EG4 Monitor Center rejected the login: %s", err)
            return "invalid_auth"
        except Eg4Error as err:
            _LOGGER.warning("EG4 Monitor Center login failed: %s", err)
            return "cannot_connect"
        if not self._plants:
            return "no_plants"
        self._client = client
        self._data.update(account)
        return None

    async def async_step_manual(self, user_input: dict[str, Any] | None = None, error: str | None = None):
        """Type the Monitor Center account in."""
        errors: dict[str, str] = {"base": error} if error else {}
        if user_input is not None:
            if err := await self._async_try_account(user_input):
                errors["base"] = err
            else:
                return await self.async_step_plant()

        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SERVER, default=DEFAULT_SERVER): SelectSelector(
                        SelectSelectorConfig(
                            options=list(SERVERS), translation_key="server",
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    # The autocomplete hints stop phone keyboards capitalising or autocorrecting the login
                    vol.Required(CONF_USERNAME): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
                    ),
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_plant(self, user_input: dict[str, Any] | None = None):
        """Step 2a: pick the station (skipped when the account has only one)."""
        if user_input is None and len(self._plants) == 1:
            user_input = {CONF_PLANT_ID: self._plants[0]["plant_id"]}
        errors: dict[str, str] = {}
        if user_input is not None:
            plant_id = user_input[CONF_PLANT_ID]
            await self.async_set_unique_id(plant_id)
            self._abort_if_unique_id_configured()
            try:
                self._inverters = await self._client.async_get_inverters(plant_id)
            except Eg4Error as err:
                _LOGGER.warning("EG4 inverter discovery failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                if not self._inverters:
                    errors["base"] = "no_inverters"
                else:
                    self._data[CONF_PLANT_ID] = plant_id
                    self._data[CONF_PLANT_NAME] = next(
                        (p["name"] for p in self._plants if p["plant_id"] == plant_id), plant_id
                    )
                    return await self.async_step_system()

        return self.async_show_form(
            step_id="plant",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PLANT_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=p["plant_id"], label=p["name"])
                                for p in self._plants
                            ],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_system(self, user_input: dict[str, Any] | None = None):
        """Step 2b: inverters and system type."""
        errors: dict[str, str] = {}
        if user_input is not None and not user_input.get(CONF_INVERTERS):
            errors[CONF_INVERTERS] = "pick_inverter"
        elif user_input is not None:
            self._data.update(user_input)
            # On one shared bank, every inverter reports the whole bank. Separate banks are added up
            separate = self._data.get(CONF_SHARED_BATTERY) is False
            serials = self._data[CONF_INVERTERS]
            banks = [await self._async_find_battery(s) for s in (serials if separate else serials[:1])]
            self._battery = {
                key: round(sum(b[key] for b in banks), 1) if all(b.get(key) for b in banks) else None
                for key in ("ah", "kwh", "packs")
            }
            self._battery["packs"] = int(self._battery["packs"]) if self._battery["packs"] else None
            self._battery["source"] = banks[0].get("source")
            if self._battery.get("kwh") and self._battery.get("packs") and len(self._data[CONF_INVERTERS]) == 1:
                # Found it, so don't ask (with several inverters, the total is worth a look). The per-pack limit is learned from the log; all of it is editable in Configure.
                self._data.update({
                    CONF_BATTERY_KWH: self._battery["kwh"],
                    CONF_PACK_COUNT: self._battery["packs"],
                    CONF_PACK_DISCHARGE_A: 0,
                    CONF_CELL_V_MAX: DEFAULT_CELL_V_MAX,
                })
                return await self.async_step_arrays()
            return await self.async_step_battery()

        serials = [i["serial"] for i in self._inverters]
        guessed = _guess_system_type(self._inverters[0]["model"])
        return self.async_show_form(
            step_id="system",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_INVERTERS, default=serials): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=i["serial"],
                                    label=f"{i['serial']} {i['model']}".strip(),
                                )
                                for i in self._inverters
                            ],
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                    vol.Required(CONF_SYSTEM_TYPE, default=guessed): SelectSelector(
                        SelectSelectorConfig(options=SYSTEM_TYPES, mode=SelectSelectorMode.DROPDOWN)
                    ),
                    vol.Required(CONF_PARALLEL_COUNT, default=len(serials)): _number(1, 10, 1),
                    vol.Required(CONF_GRIDBOSS, default=False): BooleanSelector(),
                    **({vol.Required(CONF_SHARED_BATTERY, default=True): BooleanSelector()} if len(serials) > 1 else {}),
                }
            ),
            errors=errors,
        )

    async def _async_find_battery(self, serial: str) -> dict[str, Any]:
        """The EG4 Web Monitor integration's battery-bank sensors first, then the Monitor Center BMS."""
        return ha_eg4.battery_bank(self.hass, serial) or (
            await self._client.async_get_battery(serial) if self._client else None
        ) or {}

    async def async_step_battery(self, user_input: dict[str, Any] | None = None):
        """Step 3: battery, asked only when neither the EG4 integration nor the BMS reports it."""
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_arrays()

        bank = self._battery or {}
        kwh_default = bank.get("kwh") or DEFAULT_BATTERY_KWH
        packs_default = bank.get("packs") or DEFAULT_PACK_COUNT
        return self.async_show_form(
            step_id="battery",
            description_placeholders={
                "bms": f"{bank['ah']:g} Ah × 51.2 V = {bank['kwh']:g} kWh, from the {bank['source']}"
                if bank.get("kwh") else "not reported"
            },
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BATTERY_KWH, default=kwh_default): _number(0, 1000, 0.1, "kWh"),
                    vol.Required(CONF_PACK_COUNT, default=packs_default): _number(1, 64, 1),
                    vol.Required(CONF_PACK_DISCHARGE_A, default=0): _number(0, 1000, 1, "A"),
                    vol.Required(CONF_CELL_V_MAX, default=DEFAULT_CELL_V_MAX): _number(2, 5, 0.01, "V"),
                }
            ),
        )

    async def async_step_arrays(self, user_input: dict[str, Any] | None = None):
        """Step 4: PV arrays and inverter limits (pre-filled for known system types)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            inputs, errors = _read_inputs(user_input)
            names = inputs[CONF_ARRAY_NAMES]
            limits = _split_csv(user_input.get(CONF_MPPT_LIMITS_A, ""))
            if not errors and limits and (len(limits) != len(names) or not all(_is_number(v) for v in limits)):
                errors[CONF_MPPT_LIMITS_A] = "bad_mppt_limits"
            if not errors:
                user_input = {k: v for k, v in user_input.items() if k != CONF_STRINGS}
                user_input[CONF_ARRAY_NAMES] = ",".join(names)
                user_input[CONF_MPPT_LIMITS_A] = ",".join(limits)
                self._data.update({**user_input, CONF_PV_INPUTS: [inputs]})
                return await self.async_step_arrays_next()

        profile = SYSTEM_PROFILES.get(self._data.get(CONF_SYSTEM_TYPE), EMPTY_PROFILE)
        # One name per limit, or the prefilled form would be refused
        inputs = len(_split_csv(profile["mppt_limits_a"]))
        suggested = ", ".join(f"Array {k + 1}" for k in range(inputs)) or DEFAULT_ARRAY_NAMES
        typed = user_input or {}
        return self.async_show_form(
            step_id="arrays",
            description_placeholders={"inverter": _which_inverter(self._data.get(CONF_INVERTERS, []), 0)},
            data_schema=vol.Schema(
                {
                    **_inputs_schema(typed.get(CONF_ARRAY_NAMES, suggested), typed.get(CONF_STRINGS, "")),
                    vol.Optional(
                        CONF_MPPT_LIMITS_A,
                        description={"suggested_value": typed.get(CONF_MPPT_LIMITS_A, profile["mppt_limits_a"])},
                    ): str,
                    vol.Required(CONF_PV_MAX_V, default=typed.get(CONF_PV_MAX_V, profile["pv_max_v"])): _number(0, 1500, 1, "V"),
                    vol.Required(
                        CONF_OUTPUT_CEILING_KW, default=typed.get(CONF_OUTPUT_CEILING_KW, profile["output_ceiling_kw"])
                    ): _number(0, 200, 0.1, "kW"),
                }
            ),
            errors=errors,
        )

    async def async_step_arrays_next(self, user_input: dict[str, Any] | None = None):
        """Step 4b: the solar inputs of each further inverter, one page each."""
        done = self._data[CONF_PV_INPUTS]
        serials = self._data.get(CONF_INVERTERS, [])
        errors: dict[str, str] = {}
        typed = user_input or {}
        if user_input is not None:
            inputs, errors = _read_inputs(user_input)
            if not errors:
                done.append(inputs)
                typed = {}
        if len(done) >= len(serials):
            return await self.async_step_grid()
        return self.async_show_form(
            step_id="arrays_next",
            description_placeholders={"inverter": _which_inverter(serials, len(done))},
            data_schema=vol.Schema(_inputs_schema(
                typed.get(CONF_ARRAY_NAMES, ", ".join(done[0][CONF_ARRAY_NAMES])),
                typed.get(CONF_STRINGS, ", ".join(map(str, done[0][CONF_STRINGS]))),
            )),
            errors=errors,
        )

    async def async_step_grid(self, user_input: dict[str, Any] | None = None):
        """Step 5: grid and rates."""
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_location()

        return self.async_show_form(
            step_id="grid",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_IMPORT_RATE, default=0.12): _number(0, 5, "any", "$/kWh"),
                    vol.Required(CONF_EXPORT_CREDIT, default=0.0): _number(0, 5, "any", "$/kWh"),
                    vol.Required(CONF_SERVICE_CHARGE, default=0.0): _number(0, 1000, 0.01, "$/month"),
                    vol.Optional(CONF_UTILITY_NAME): str,
                    vol.Required(CONF_NOMINAL_VOLTAGE, default=DEFAULT_NOMINAL_VOLTAGE): _number(100, 480, 1, "V"),
                    vol.Required(CONF_HV_WATCH, default=DEFAULT_HV_WATCH): _number(0, 500, 1, "V"),
                    vol.Required(CONF_HV_ACT, default=DEFAULT_HV_ACT): _number(0, 500, 1, "V"),
                }
            ),
        )
    async def async_step_location(self, user_input: dict[str, Any] | None = None):
        """Last step: where the report goes. A new dashboard, a tab on an existing one, or nowhere."""
        if user_input is not None:
            self._data[OPT_REPORT_LOCATION] = user_input[OPT_REPORT_LOCATION]
            options = {} if self._data.get(CONF_USERNAME) else {OPT_DATA_SOURCE: DATA_SOURCE_RECORDER}
            return self.async_create_entry(title=self._data[CONF_PLANT_NAME], data=self._data, options=options)
        return self.async_show_form(
            step_id="location",
            data_schema=vol.Schema({vol.Required(OPT_REPORT_LOCATION, default=TARGET_NEW): _location_selector(self.hass)}),
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            client = Eg4MonitorClient(
                async_create_clientsession(self.hass),
                base_url_for(entry.data),
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            try:
                await client.async_login()
            except Eg4AuthError:
                errors["base"] = "invalid_auth"
            except Eg4Error:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return Eg4SolarReportOptionsFlow()


def _default_unit(hass) -> str:
    return "f" if hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT else "c"


def _to_unit(c_value: float, unit: str) -> float:
    return round(c_value * 9 / 5 + 32) if unit == "F" else c_value


def _from_unit(value: float, unit: str) -> float:
    return round((value - 32) * 5 / 9, 1) if unit == "F" else value


class Eg4SolarReportOptionsFlow(OptionsFlow):
    """Report settings and system facts, each inverter's solar inputs, then temperature thresholds in the chosen unit."""

    def __init__(self) -> None:
        self._opts: dict[str, Any] = {}
        self._pv_inputs: list[dict[str, list]] = []

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            self._opts = {**self.config_entry.options, **user_input}
            if not user_input.get(OPT_FLOOR_ENTITY):
                self._opts.pop(OPT_FLOOR_ENTITY, None)
            if self._opts.get(OPT_NOTIFY_SERVICE) == NOTIFY_NONE:
                self._opts.pop(OPT_NOTIFY_SERVICE)
            return await self.async_step_inputs()

        opts = self.config_entry.options
        data = self.config_entry.data
        # Without an EG4 login there is no export to download
        sources = DATA_SOURCES if data.get(CONF_USERNAME) else [DATA_SOURCE_RECORDER]
        source = opts.get(OPT_DATA_SOURCE, DATA_SOURCE_EXPORT)
        schema: dict[Any, Any] = {
            vol.Required(OPT_DATA_SOURCE, default=source if source in sources else sources[0]): SelectSelector(
                SelectSelectorConfig(options=sources, translation_key="data_source", mode=SelectSelectorMode.LIST)
            ),
            vol.Required(OPT_WEEKLY_ENABLED, default=opts.get(OPT_WEEKLY_ENABLED, False)): BooleanSelector(),
            vol.Required(OPT_WEEKLY_DAY, default=opts.get(OPT_WEEKLY_DAY, DEFAULT_WEEKLY_DAY)): SelectSelector(
                SelectSelectorConfig(options=WEEKDAYS, translation_key="weekday", mode=SelectSelectorMode.DROPDOWN)
            ),
            vol.Required(OPT_WEEKLY_TIME, default=opts.get(OPT_WEEKLY_TIME, DEFAULT_WEEKLY_TIME)): TimeSelector(),
            vol.Required(OPT_OUTAGE_ENABLED, default=opts.get(OPT_OUTAGE_ENABLED, False)): BooleanSelector(),
        }
        outage_key = (
            vol.Optional(OPT_OUTAGE_ENTITY, description={"suggested_value": opts[OPT_OUTAGE_ENTITY]})
            if opts.get(OPT_OUTAGE_ENTITY)
            else vol.Optional(OPT_OUTAGE_ENTITY)
        )
        schema[outage_key] = EntitySelector(EntitySelectorConfig(domain="binary_sensor"))
        schema[vol.Required(OPT_OUTAGE_DELAY, default=opts.get(OPT_OUTAGE_DELAY, DEFAULT_OUTAGE_DELAY))] = _number(0, 240, 1, "min")
        notify = _notify_value(opts.get(OPT_NOTIFY_SERVICE))
        schema[vol.Required(OPT_NOTIFY_SERVICE, default=notify)] = _notify_selector(self.hass, notify)
        schema[vol.Required(OPT_NOTIFY_SEVERITIES, default=opts.get(OPT_NOTIFY_SEVERITIES, [SEVERITY_ACT]))] = SelectSelector(
            SelectSelectorConfig(
                options=[SEVERITY_ACT, SEVERITY_WATCH, SEVERITY_INFO],
                translation_key="severity",
                multiple=True,
                mode=SelectSelectorMode.LIST,
            )
        )
        schema[vol.Optional(OPT_KNOWN_ISSUES, description={"suggested_value": opts.get(OPT_KNOWN_ISSUES, "")})] = str
        # System facts found at setup, correctable here
        schema[vol.Required(CONF_BATTERY_KWH, default=opts.get(CONF_BATTERY_KWH, data.get(CONF_BATTERY_KWH, 0)))] = _number(0, 1000, 0.1, "kWh")
        schema[vol.Required(CONF_PACK_COUNT, default=opts.get(CONF_PACK_COUNT, data.get(CONF_PACK_COUNT, DEFAULT_PACK_COUNT)))] = _number(1, 64, 1)
        schema[vol.Required(CONF_PACK_DISCHARGE_A, default=opts.get(CONF_PACK_DISCHARGE_A, data.get(CONF_PACK_DISCHARGE_A, 0)))] = _number(0, 1000, 1, "A")
        if len(data.get(CONF_INVERTERS, [])) > 1:
            shared = opts.get(CONF_SHARED_BATTERY, data.get(CONF_SHARED_BATTERY, True))
            schema[vol.Required(CONF_SHARED_BATTERY, default=shared)] = BooleanSelector()
        floor_key = (
            vol.Optional(OPT_FLOOR_ENTITY, description={"suggested_value": opts[OPT_FLOOR_ENTITY]})
            if opts.get(OPT_FLOOR_ENTITY)
            else vol.Optional(OPT_FLOOR_ENTITY)
        )
        schema[floor_key] = EntitySelector(EntitySelectorConfig(domain=["input_number", "number", "sensor"]))
        schema[vol.Required(CONF_HV_WATCH, default=opts.get(CONF_HV_WATCH, data.get(CONF_HV_WATCH, DEFAULT_HV_WATCH)))] = _number(0, 500, 1, "V")
        schema[vol.Required(CONF_HV_ACT, default=opts.get(CONF_HV_ACT, data.get(CONF_HV_ACT, DEFAULT_HV_ACT)))] = _number(0, 500, 1, "V")
        schema[vol.Required(OPT_REPORT_LOCATION, default=opts.get(OPT_REPORT_LOCATION, data.get(OPT_REPORT_LOCATION, TARGET_NEW)))] = _location_selector(self.hass)
        schema[vol.Required(OPT_TEMP_UNIT, default=opts.get(OPT_TEMP_UNIT, _default_unit(self.hass)))] = SelectSelector(
            SelectSelectorConfig(options=["f", "c"], translation_key="temp_unit", mode=SelectSelectorMode.LIST)
        )
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))

    async def async_step_inputs(self, user_input: dict[str, Any] | None = None):
        """The solar inputs, one page per inverter."""
        data = self.config_entry.data
        current = pv_inputs_for(data, self.config_entry.options)
        errors: dict[str, str] = {}
        typed = user_input or {}
        if user_input is not None:
            inputs, errors = _read_inputs(user_input)
            if not errors:
                self._pv_inputs.append(inputs)
                typed = {}
        k = len(self._pv_inputs)
        if k >= len(current):
            self._opts[CONF_PV_INPUTS] = self._pv_inputs
            return await self.async_step_temperatures()
        return self.async_show_form(
            step_id="inputs",
            description_placeholders={"inverter": _which_inverter(data.get(CONF_INVERTERS, []), k)},
            data_schema=vol.Schema(_inputs_schema(
                typed.get(CONF_ARRAY_NAMES, ", ".join(current[k]["array_names"]) or DEFAULT_ARRAY_NAMES),
                typed.get(CONF_STRINGS, ", ".join(map(str, current[k]["strings_per_input"]))),
            )),
            errors=errors,
        )

    async def async_step_temperatures(self, user_input: dict[str, Any] | None = None):
        """Thresholds shown and entered in the chosen unit; stored in °C."""
        unit = str(self._opts.get(OPT_TEMP_UNIT, "c")).upper()
        if user_input is not None:
            stored = {k: _from_unit(v, unit) for k, v in user_input.items()}
            # temp_imbalance (removed in 0.1.6) may still be stored; drop it so it isn't carried forward
            kept = {k: v for k, v in self._opts.items() if k != "temp_imbalance"}
            # Saving here is how an admin puts the report back where they chose (setup re-places it on reload)
            data = {k: v for k, v in self.config_entry.data.items() if k != "report_placed_at"}
            self.hass.config_entries.async_update_entry(self.config_entry, data=data)
            return self.async_create_entry(data={**kept, **stored})

        opts = self.config_entry.options
        sym = "°F" if unit == "F" else "°C"
        schema: dict[Any, Any] = {}
        for cls, (watch, act) in TEMP_THRESHOLDS.items():
            for level, default in (("watch", watch), ("act", act)):
                key = f"temp_{cls}_{level}"
                current = _to_unit(opts.get(key, default), unit)
                schema[vol.Required(key, default=current)] = _number(-20, 300, 1, sym)
        return self.async_show_form(step_id="temperatures", data_schema=vol.Schema(schema))
