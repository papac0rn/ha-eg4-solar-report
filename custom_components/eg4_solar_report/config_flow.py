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
    ObjectSelector,
    ObjectSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from . import ha_eg4, rates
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
    CONF_TIME_OF_USE,
    CONF_TOU_HOLIDAYS,
    CONF_TOU_OBSERVED,
    CONF_TOU_RATES,
    CONF_USERNAME,
    CONF_UTILITY_NAME,
    DEFAULT_ARRAY_NAMES,
    MAX_INPUTS,
    MAX_PRICE,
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
    option_or_data,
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


def _is_limit(value: str) -> bool:
    """A current limit in amps; 0 leaves that input unchecked. Also refuses nan and inf."""
    try:
        return 0 <= float(value) <= 1000
    except ValueError:
        return False


def _read_inputs(user_input: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """One inverter's solar inputs (and packs) as typed, plus any form errors."""
    names = _split_csv(user_input[CONF_ARRAY_NAMES])
    strings = _split_csv(user_input.get(CONF_STRINGS, ""))
    limits = _split_csv(user_input.get(CONF_MPPT_LIMITS_A, ""))
    # The other fields go by the names, so those come first
    if not names:
        return {}, {CONF_ARRAY_NAMES: "no_arrays"}
    if len(names) > MAX_INPUTS:
        return {}, {CONF_ARRAY_NAMES: "too_many_arrays"}
    errors = {}
    if strings and (len(strings) != len(names) or not all(s.isdecimal() and 1 <= int(s) <= 20 for s in strings)):
        errors[CONF_STRINGS] = "bad_strings"
    if limits and (len(limits) != len(names) or not all(_is_limit(v) for v in limits)):
        errors[CONF_MPPT_LIMITS_A] = "bad_mppt_limits"
    if errors:
        return {}, errors
    inputs = {
        CONF_ARRAY_NAMES: names,
        CONF_STRINGS: [int(s) for s in strings],
        CONF_MPPT_LIMITS_A: [float(v) for v in limits],
    }
    if CONF_PACK_COUNT in user_input:
        inputs[CONF_PACK_COUNT] = int(user_input[CONF_PACK_COUNT])
    return inputs, {}


def _as_typed(inputs: dict[str, Any]) -> dict[str, Any]:
    """Stored inputs the way the form shows them."""
    return {
        CONF_ARRAY_NAMES: ", ".join(inputs[CONF_ARRAY_NAMES]) or DEFAULT_ARRAY_NAMES,
        CONF_STRINGS: ", ".join(map(str, inputs[CONF_STRINGS])),
        CONF_MPPT_LIMITS_A: ", ".join(f"{v:g}" for v in inputs[CONF_MPPT_LIMITS_A]),
    }


def _inputs_schema(shown: dict[str, Any], packs: int | None) -> dict[Any, Any]:
    """The fields for one inverter. A field the user emptied is missing from what was typed, and stays empty."""
    schema: dict[Any, Any] = {vol.Required(CONF_ARRAY_NAMES, default=shown.get(CONF_ARRAY_NAMES, "")): str}
    for key in (CONF_STRINGS, CONF_MPPT_LIMITS_A):
        schema[vol.Optional(key, description={"suggested_value": shown.get(key, "")})] = str
    if packs is not None:
        schema[vol.Required(CONF_PACK_COUNT, default=shown.get(CONF_PACK_COUNT, packs))] = _number(1, 64, 1)
    return schema


def _share_of_packs(total: float | None, count: int, k: int) -> int:
    """An even split to start from, adding up to the total."""
    each, rest = divmod(int(total or 0), count)
    return max(each + (k < rest), 1)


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


def _price_schema(shown: dict[str, Any]) -> dict[Any, Any]:
    """The plain prices, and whether they change during the day."""
    return {
        vol.Required(CONF_IMPORT_RATE, default=shown.get(CONF_IMPORT_RATE) or 0.0): _number(0, MAX_PRICE, "any", "$/kWh"),
        vol.Required(CONF_EXPORT_CREDIT, default=shown.get(CONF_EXPORT_CREDIT) or 0.0): _number(0, MAX_PRICE, "any", "$/kWh"),
        vol.Required(CONF_TIME_OF_USE, default=bool(shown.get(CONF_TIME_OF_USE))): BooleanSelector(),
    }


def _choices(values: list[str], key: str, multiple: bool = False) -> SelectSelector:
    return SelectSelector(SelectSelectorConfig(
        options=values, translation_key=key, multiple=multiple, mode=SelectSelectorMode.DROPDOWN))


def _rate_list() -> ObjectSelector:
    """A list of rates, each edited in its own window. The labels are under selector.tou_rate in the translations."""
    months = [SelectOptionDict(value=str(k), label=name) for k, name in enumerate(rates.MONTH_NAMES, 1)]
    days = [SelectOptionDict(value=rates.DAYS_ALL, label="Every day"),
            SelectOptionDict(value=rates.DAYS_WEEKDAYS, label="Weekdays"),
            SelectOptionDict(value=rates.DAYS_WEEKENDS, label="Weekends (and the holidays you pick)")]

    def plain(selector) -> dict[str, Any]:
        # Home Assistant 2025.7 only takes the plain form inside a list
        return selector.serialize()["selector"]

    # No upper limit on the price here: a price typed in cents gets a message that says so
    price = plain(_number(0, 10000, "any", "$/kWh"))
    return ObjectSelector(ObjectSelectorConfig(
        multiple=True, label_field="name", description_field="price", translation_key="tou_rate",
        fields={
            "name": {"required": True, "selector": plain(TextSelector())},
            "price": {"required": True, "selector": price},
            "start": {"required": True, "selector": plain(TimeSelector())},
            "end": {"required": True, "selector": plain(TimeSelector())},
            "days": {"selector": plain(SelectSelector(
                SelectSelectorConfig(options=days, mode=SelectSelectorMode.DROPDOWN)))},
            "months": {"selector": plain(SelectSelector(
                SelectSelectorConfig(options=months, multiple=True, mode=SelectSelectorMode.DROPDOWN)))},
            "credit": {"selector": price},
        },
    ))


def _rate_error(rate: dict[str, Any]) -> str | None:
    """What is wrong with one typed rate. Home Assistant before 2025.11 doesn't check the fields inside a list."""
    try:
        price, credit = rates.amount(rate.get("price")), rates.amount(rate.get("credit"))
        rates.minutes(rate["start"]), rates.minutes(rate["end"])
    except (KeyError, TypeError, ValueError):
        return "rate_incomplete"
    if price is None or not str(rate.get("name") or "").strip():
        return "rate_incomplete"
    if min(price, credit or 0) < 0:
        return "price_below_zero"
    return "price_in_cents" if max(price, credit or 0) > MAX_PRICE else None


class _RatePages:
    """The time-of-use pages, the same in setup and in Configure."""

    def _rate_store(self) -> dict[str, Any]:
        """Where the answers go."""
        raise NotImplementedError

    def _rate_value(self, key: str) -> Any:
        return self._rate_store().get(key)

    async def _async_rates_done(self):
        raise NotImplementedError

    def _prices(self, typed: dict[str, Any]) -> rates.Prices:
        return rates.Prices(self._rate_value(CONF_IMPORT_RATE) or 0, self._rate_value(CONF_EXPORT_CREDIT) or 0,
                            typed[CONF_TOU_RATES], typed[CONF_TOU_HOLIDAYS], typed[CONF_TOU_OBSERVED])

    async def async_step_tou(self, user_input: dict[str, Any] | None = None):
        """The rates, and which holidays count as a weekend."""
        errors: dict[str, str] = {}
        unused = ""
        shown = user_input if user_input is not None else {
            key: self._rate_value(key) for key in (CONF_TOU_RATES, CONF_TOU_HOLIDAYS, CONF_TOU_OBSERVED)
        }
        # An emptied list is missing from what the page sends
        shown = {CONF_TOU_RATES: shown.get(CONF_TOU_RATES) or [], CONF_TOU_HOLIDAYS: shown.get(CONF_TOU_HOLIDAYS) or [],
                 CONF_TOU_OBSERVED: shown.get(CONF_TOU_OBSERVED) or rates.OBSERVED_NONE}
        if user_input is not None:
            listed = shown[CONF_TOU_RATES]
            if not listed:
                # An empty list is one price all day
                self._rate_store().update({**shown, CONF_TIME_OF_USE: False})
                return await self._async_rates_done()
            if wrong := next(filter(None, map(_rate_error, listed)), None):
                errors[CONF_TOU_RATES] = wrong
            elif hidden := self._prices(shown).never_used():
                errors[CONF_TOU_RATES] = "rate_never_used"
                unused = ", ".join(hidden)
            else:
                self._rate_store().update(shown)
                return await self.async_step_tou_check()
        return self.async_show_form(
            step_id="tou",
            description_placeholders={
                "price": rates.cents(self._rate_value(CONF_IMPORT_RATE) or 0),
                "unused": unused,
            },
            data_schema=vol.Schema({
                vol.Optional(CONF_TOU_RATES, description={"suggested_value": shown[CONF_TOU_RATES]}): _rate_list(),
                vol.Optional(CONF_TOU_HOLIDAYS, description={"suggested_value": shown[CONF_TOU_HOLIDAYS]}):
                    _choices(rates.HOLIDAYS, "tou_holiday", multiple=True),
                vol.Required(CONF_TOU_OBSERVED, default=shown[CONF_TOU_OBSERVED]):
                    _choices(rates.OBSERVED_CHOICES, "tou_observed"),
            }),
            errors=errors,
        )

    async def async_step_tou_check(self, user_input: dict[str, Any] | None = None):
        """The plan in words, so a wrong hour or month is seen before it is saved."""
        store = self._rate_store()
        return self.async_show_menu(
            step_id="tou_check", menu_options=["tou_done", "tou"],
            description_placeholders={"plan": self._prices(store).describe()},
        )

    async def async_step_tou_done(self, user_input: dict[str, Any] | None = None):
        return await self._async_rates_done()


class Eg4SolarReportConfigFlow(_RatePages, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._client: Eg4MonitorClient | None = None
        self._plants: list[dict[str, Any]] = []
        self._inverters: list[dict[str, Any]] = []
        self._battery: dict[str, Any] | None = None
        self._bank_packs: list[int | None] = []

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
        self._data[CONF_PLANT_NAME] = "EG4 system"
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
            if not self._client:
                # Named after an inverter that was picked, so the others can still be set up on their own
                self._data[CONF_PLANT_ID] = f"web_monitor_{user_input[CONF_INVERTERS][0]}"
                await self.async_set_unique_id(self._data[CONF_PLANT_ID])
                self._abort_if_unique_id_configured()
            # On one shared bank, every inverter reports the whole bank. Separate banks are added up
            separate = self._data.get(CONF_SHARED_BATTERY) is False
            serials = self._data[CONF_INVERTERS]
            banks = [await self._async_find_battery(s) for s in (serials if separate else serials[:1])]
            self._bank_packs = [b.get("packs") for b in banks]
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
                    # With a bank per inverter, the count is asked with each inverter's solar inputs
                    **({} if self._separate_banks() else {vol.Required(CONF_PACK_COUNT, default=packs_default): _number(1, 64, 1)}),
                    vol.Required(CONF_PACK_DISCHARGE_A, default=0): _number(0, 1000, 1, "A"),
                    vol.Required(CONF_CELL_V_MAX, default=DEFAULT_CELL_V_MAX): _number(2, 5, 0.01, "V"),
                }
            ),
        )

    def _separate_banks(self) -> bool:
        return len(self._data.get(CONF_INVERTERS, [])) > 1 and self._data.get(CONF_SHARED_BATTERY) is False

    def _packs_shown(self, k: int) -> int | None:
        """The pack count to start from for inverter k, or None when it isn't asked."""
        if not self._separate_banks():
            return None
        found = self._bank_packs[k] if k < len(self._bank_packs) else None
        return found or DEFAULT_PACK_COUNT

    async def async_step_arrays(self, user_input: dict[str, Any] | None = None):
        """Step 4: the first inverter's PV arrays, and the inverter limits (pre-filled for known system types)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            inputs, errors = _read_inputs(user_input)
            if not errors:
                self._data.update({
                    CONF_PV_MAX_V: user_input[CONF_PV_MAX_V],
                    CONF_OUTPUT_CEILING_KW: user_input[CONF_OUTPUT_CEILING_KW],
                    CONF_ARRAY_NAMES: ",".join(inputs[CONF_ARRAY_NAMES]),
                    CONF_MPPT_LIMITS_A: ",".join(f"{v:g}" for v in inputs[CONF_MPPT_LIMITS_A]),
                    CONF_PV_INPUTS: [inputs],
                })
                return await self.async_step_arrays_next()

        profile = SYSTEM_PROFILES.get(self._data.get(CONF_SYSTEM_TYPE), EMPTY_PROFILE)
        # One name per limit, or the prefilled form would be refused
        count = len(_split_csv(profile["mppt_limits_a"]))
        shown = user_input if user_input is not None else {
            CONF_ARRAY_NAMES: ", ".join(f"Array {k + 1}" for k in range(count)) or DEFAULT_ARRAY_NAMES,
            CONF_MPPT_LIMITS_A: profile["mppt_limits_a"],
        }
        return self.async_show_form(
            step_id="arrays",
            description_placeholders={"inverter": _which_inverter(self._data.get(CONF_INVERTERS, []), 0)},
            data_schema=vol.Schema(
                {
                    **_inputs_schema(shown, self._packs_shown(0)),
                    vol.Required(CONF_PV_MAX_V, default=shown.get(CONF_PV_MAX_V, profile["pv_max_v"])): _number(0, 1500, 1, "V"),
                    vol.Required(
                        CONF_OUTPUT_CEILING_KW, default=shown.get(CONF_OUTPUT_CEILING_KW, profile["output_ceiling_kw"])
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
        shown = user_input
        if user_input is not None:
            inputs, errors = _read_inputs(user_input)
            if not errors:
                done.append(inputs)
                shown = None
        if len(done) >= len(serials):
            if self._separate_banks():
                self._data[CONF_PACK_COUNT] = sum(i[CONF_PACK_COUNT] for i in done)
            return await self.async_step_grid()
        return self.async_show_form(
            step_id="arrays_next",
            description_placeholders={"inverter": _which_inverter(serials, len(done))},
            data_schema=vol.Schema(_inputs_schema(
                _as_typed(done[0]) if shown is None else shown, self._packs_shown(len(done)),
            )),
            errors=errors,
        )

    async def async_step_grid(self, user_input: dict[str, Any] | None = None):
        """Step 5: grid and rates."""
        if user_input is not None:
            self._data.update(user_input)
            return await (self.async_step_tou() if user_input[CONF_TIME_OF_USE] else self.async_step_location())

        return self.async_show_form(
            step_id="grid",
            data_schema=vol.Schema(
                {
                    **_price_schema({CONF_IMPORT_RATE: 0.12}),
                    vol.Required(CONF_SERVICE_CHARGE, default=0.0): _number(0, 1000, 0.01, "$/month"),
                    vol.Optional(CONF_UTILITY_NAME): str,
                    vol.Required(CONF_NOMINAL_VOLTAGE, default=DEFAULT_NOMINAL_VOLTAGE): _number(100, 480, 1, "V"),
                    vol.Required(CONF_HV_WATCH, default=DEFAULT_HV_WATCH): _number(0, 500, 1, "V"),
                    vol.Required(CONF_HV_ACT, default=DEFAULT_HV_ACT): _number(0, 500, 1, "V"),
                }
            ),
        )

    def _rate_store(self) -> dict[str, Any]:
        return self._data

    async def _async_rates_done(self):
        return await self.async_step_location()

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


class Eg4SolarReportOptionsFlow(_RatePages, OptionsFlow):
    """Either the electricity prices, or the report settings: system facts, each inverter's solar inputs, then temperature thresholds in the chosen unit."""

    def __init__(self) -> None:
        self._opts: dict[str, Any] = {}
        self._pv_inputs: list[dict[str, list]] = []

    def _separate_banks(self, opts) -> bool:
        data = self.config_entry.data
        return len(data.get(CONF_INVERTERS, [])) > 1 and opts.get(
            CONF_SHARED_BATTERY, data.get(CONF_SHARED_BATTERY, True)) is False

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(step_id="init", menu_options=["settings", "prices"])

    def _rate_store(self) -> dict[str, Any]:
        return self._opts

    def _rate_value(self, key: str) -> Any:
        return option_or_data(self._opts, self.config_entry.data, key)

    async def _async_rates_done(self):
        return self.async_create_entry(data=self._opts)

    async def async_step_prices(self, user_input: dict[str, Any] | None = None):
        """What electricity costs. Nothing else is asked, because prices change more often than the rest."""
        self._opts = {**self.config_entry.options, **(user_input or {})}
        if user_input is not None:
            return await (self.async_step_tou() if user_input[CONF_TIME_OF_USE] else self._async_rates_done())
        shown = {key: self._rate_value(key) for key in (CONF_IMPORT_RATE, CONF_EXPORT_CREDIT, CONF_TIME_OF_USE)}
        return self.async_show_form(step_id="prices", data_schema=vol.Schema(_price_schema(shown)))

    async def async_step_settings(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            self._opts = {**self.config_entry.options, **user_input}
            # An emptied field is missing from what the page sends
            for key in (OPT_FLOOR_ENTITY, OPT_OUTAGE_ENTITY, OPT_KNOWN_ISSUES):
                if not user_input.get(key):
                    self._opts.pop(key, None)
            if self._opts.get(OPT_NOTIFY_SERVICE) == NOTIFY_NONE:
                self._opts.pop(OPT_NOTIFY_SERVICE)
            if self._separate_banks(self.config_entry.options) and not self._separate_banks(self._opts):
                return await self.async_step_shared_battery()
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
        if not self._separate_banks(opts):  # otherwise asked per inverter, on the next pages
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
        return self.async_show_form(step_id="settings", data_schema=vol.Schema(schema))

    async def async_step_shared_battery(self, user_input: dict[str, Any] | None = None):
        """The batteries were just changed from separate to shared: the count so far is of all the banks together."""
        if user_input is not None:
            self._opts[CONF_PACK_COUNT] = int(user_input[CONF_PACK_COUNT])
            return await self.async_step_inputs()
        seen = [(ha_eg4.battery_bank(self.hass, s) or {}).get("packs") for s in self.config_entry.data[CONF_INVERTERS]]
        found = max((n for n in seen if n), default=None)
        field = vol.Required(CONF_PACK_COUNT, default=found) if found else vol.Required(CONF_PACK_COUNT)
        return self.async_show_form(step_id="shared_battery", data_schema=vol.Schema({field: _number(1, 64, 1)}))

    async def async_step_inputs(self, user_input: dict[str, Any] | None = None):
        """The solar inputs, one page per inverter."""
        data = self.config_entry.data
        serials = data.get(CONF_INVERTERS, [])
        current = pv_inputs_for(data, self.config_entry.options)
        errors: dict[str, str] = {}
        shown = user_input
        if user_input is not None:
            inputs, errors = _read_inputs(user_input)
            if not errors:
                self._pv_inputs.append(inputs)
                shown = None
        k = len(self._pv_inputs)
        separate = self._separate_banks(self._opts)
        if k >= len(current):
            self._opts[CONF_PV_INPUTS] = self._pv_inputs
            if separate:
                self._opts[CONF_PACK_COUNT] = sum(i[CONF_PACK_COUNT] for i in self._pv_inputs)
            return await self.async_step_temperatures()
        packs = None
        if separate:
            total = self._opts.get(CONF_PACK_COUNT) or data.get(CONF_PACK_COUNT)
            found = (ha_eg4.battery_bank(self.hass, serials[k]) or {}).get("packs")
            packs = current[k][CONF_PACK_COUNT] or found or _share_of_packs(total, len(serials), k)
        return self.async_show_form(
            step_id="inputs",
            description_placeholders={"inverter": _which_inverter(serials, k)},
            data_schema=vol.Schema(_inputs_schema(_as_typed(current[k]) if shown is None else shown, packs)),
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
