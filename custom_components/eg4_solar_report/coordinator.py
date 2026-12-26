from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, UnitOfTemperature
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.util import dt as dt_util

from . import analyzer, charts, gridprot, ha_eg4, parallel, recorder_source, throttle
from .api import Eg4AuthError, Eg4Error, Eg4MonitorClient
from .const import (
    DOMAIN,
    CONF_BATTERY_KWH,
    CONF_CELL_V_MAX,
    CONF_GRIDBOSS,
    CONF_OUTPUT_CEILING_KW,
    CONF_PACK_COUNT,
    CONF_PACK_DISCHARGE_A,
    CONF_PARALLEL_COUNT,
    CONF_SHARED_BATTERY,
    CONF_PV_MAX_V,
    CONF_SERVICE_CHARGE,
    CONF_TIME_OF_USE,
    CONF_TOU_HOLIDAYS,
    CONF_TOU_OBSERVED,
    CONF_TOU_RATES,
    CONF_UTILITY_NAME,
    CONF_EXPORT_CREDIT,
    CONF_HV_ACT,
    CONF_HV_WATCH,
    CONF_IMPORT_RATE,
    CONF_INVERTERS,
    CONF_NOMINAL_VOLTAGE,
    CONF_PASSWORD,
    CONF_SERVER,
    CONF_SYSTEM_TYPE,
    CONF_USERNAME,
    DEFAULT_OUTAGE_DELAY,
    DEFAULT_WEEKLY_DAY,
    DEFAULT_WEEKLY_TIME,
    EVENT_REPORT_GENERATED,
    OPT_KNOWN_ISSUES,
    DATA_SOURCE_EXPORT,
    DATA_SOURCE_RECORDER,
    OPT_DATA_SOURCE,
    OPT_FLOOR_ENTITY,
    NOTIFY_NONE,
    OPT_NOTIFY_SERVICE,
    OPT_NOTIFY_SEVERITIES,
    OPT_OUTAGE_DELAY,
    OPT_OUTAGE_ENABLED,
    OPT_OUTAGE_ENTITY,
    OPT_WEEKLY_DAY,
    OPT_WEEKLY_ENABLED,
    OPT_WEEKLY_TIME,
    PERIOD_7_DAYS,
    PERIOD_TODAY,
    TEMP_THRESHOLDS,
    OPT_TEMP_UNIT,
    SERVERS,
    base_url_for,
    SEVERITY_ACT,
    VERDICT_ERROR,
    WEEKDAYS,
    option_or_data,
    pv_inputs_for,
)

_LOGGER = logging.getLogger(__name__)

# Grid-protection voltage limits and Volt-Watt curves rarely change; refresh every 30 days or on firmware change
GRID_PROT_CACHE_TTL = timedelta(days=30)
# After an incomplete read, wait a day before asking for the missing part again
GRID_PROT_RETRY = timedelta(days=1)


class ReportManager:
    """Owns the report controls, runs the analyzer, and schedules the automatic runs."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        # Set up from EG4 Web Monitor means no EG4 login, so there is nothing to ask EG4 with
        self.client: Eg4MonitorClient | None = Eg4MonitorClient(
            async_create_clientsession(hass),
            base_url_for(entry.data),
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
        ) if entry.data.get(CONF_USERNAME) else None
        self.period: str = PERIOD_TODAY
        self.end_date: date = dt_util.now().date()
        self.report: dict[str, Any] | None = None
        # The inverter's grid-protection parameters (read-only), cached in Store with a 30-day TTL
        self.grid_protection_raw: dict[str, Any] = {}
        self.grid_protection_updated: datetime | None = None
        # Last firmware seen, and the most recent change, so a behaviour shift can be tied to an update
        self.firmware: str | None = None
        self.firmware_changed: dict[str, str] | None = None
        # Days each warning or fault code came up on, so a report can tell a one-off from a pattern
        self.code_history: dict[str, list[str]] = {}
        self._guard = throttle.RequestGuard()
        self.error: str | None = None
        self.last_generated: datetime | None = None
        self.charts: dict[str, bytes] = charts.render_placeholders()
        self.charts_updated: datetime = dt_util.utcnow()
        # The last report survives restarts
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self.running = False
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._outage_timer: Callable[[], None] | None = None

    # Listener plumbing (same pattern as the entities in ha-mak-grill)
    def register_listener(self, cb: Callable[[], None]) -> None:
        self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        if cb in self._listeners:
            self._listeners.remove(cb)

    @callback
    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            cb()

    async def async_load(self) -> None:
        """Bring back the last report and its charts after a restart."""
        saved = await self._store.async_load()
        if not saved:
            return
        self.report = saved.get("report")
        self.firmware = saved.get("firmware")
        self.firmware_changed = saved.get("firmware_changed")
        self.code_history = saved.get("code_history") or {}
        self._guard.restore(saved.get("request_guard"))
        self.grid_protection_raw = saved.get("grid_protection_raw") or {}
        if saved.get("grid_protection_updated"):
            self.grid_protection_updated = dt_util.parse_datetime(saved["grid_protection_updated"])
        self.period = saved.get("period", self.period)
        if saved.get("last_generated"):
            self.last_generated = dt_util.parse_datetime(saved["last_generated"])
        charts_saved = saved.get("charts") or {}
        if charts_saved:
            self.charts = {k: v.encode("utf-8") for k, v in charts_saved.items()}
            self.charts_updated = dt_util.utcnow()

    async def _async_save(self) -> None:
        await self._store.async_save({
            "report": self.report,
            "period": self.period,
            "last_generated": self.last_generated.isoformat() if self.last_generated else None,
            "charts": {k: v.decode("utf-8") for k, v in self.charts.items()},
            "firmware": self.firmware,
            "firmware_changed": self.firmware_changed,
            "code_history": self.code_history,
            "request_guard": self._guard.as_dict(),
            "grid_protection_raw": self.grid_protection_raw,
            "grid_protection_updated": (
                self.grid_protection_updated.isoformat() if self.grid_protection_updated else None
            ),
        })

    @callback
    def async_start(self) -> None:
        opts = self.entry.options
        # The end date follows today unless the user picks another day
        self._unsubs.append(
            async_track_time_change(self.hass, self._midnight, hour=0, minute=0, second=5)
        )
        if opts.get(OPT_WEEKLY_ENABLED):
            hh, mm, ss = (int(p) for p in opts.get(OPT_WEEKLY_TIME, DEFAULT_WEEKLY_TIME).split(":"))
            self._unsubs.append(
                async_track_time_change(self.hass, self._weekly, hour=hh, minute=mm, second=ss)
            )
        outage_entity = opts.get(OPT_OUTAGE_ENTITY)
        if opts.get(OPT_OUTAGE_ENABLED) and outage_entity:
            self._unsubs.append(
                async_track_state_change_event(self.hass, [outage_entity], self._outage_changed)
            )

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._outage_timer:
            self._outage_timer()
            self._outage_timer = None

    @callback
    def _midnight(self, now: datetime) -> None:
        self.end_date = now.date()
        self._notify_listeners()

    @callback
    def _weekly(self, now: datetime) -> None:
        day = self.entry.options.get(OPT_WEEKLY_DAY, DEFAULT_WEEKLY_DAY)
        if WEEKDAYS[now.weekday()] != day:
            return
        self.hass.async_create_task(
            self.async_generate(PERIOD_7_DAYS, now.date(), trigger="weekly")
        )

    @callback
    def _outage_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        # Run once the grid is back (off-grid sensor on -> off), after EG4's cloud catches up
        if not (old and new and old.state == STATE_ON and new.state == STATE_OFF):
            return
        if self._outage_timer:
            self._outage_timer()
        delay = int(self.entry.options.get(OPT_OUTAGE_DELAY, DEFAULT_OUTAGE_DELAY)) * 60

        @callback
        def _run(_now: datetime) -> None:
            self._outage_timer = None
            self.hass.async_create_task(
                self.async_generate(PERIOD_TODAY, dt_util.now().date(), trigger="outage")
            )

        self._outage_timer = async_call_later(self.hass, delay, _run)

    def report_range(self, period: str, end: date) -> tuple[date, date]:
        if period == PERIOD_7_DAYS:
            return end - timedelta(days=6), end
        return end, end

    def _param(self, name: str) -> float | None:
        try:
            return float(self.grid_protection_raw[name])
        except (KeyError, TypeError, ValueError):
            return None

    def _soc_floor(self) -> float | None:
        """The on-grid floor. A value above 60 % is a temporary raise (EV protect, storm hold), not the normal floor,
        so the report falls back to the inverter parameter or to the floor seen in the log."""
        serial = self.entry.data[CONF_INVERTERS][0]
        chosen = self.entry.options.get(OPT_FLOOR_ENTITY)
        if chosen:
            state = self.hass.states.get(chosen)
            try:
                value = float(state.state) if state else None
            except ValueError:
                value = None
            if value is not None and 0 < value <= 100:
                return value
        for value in (ha_eg4.soc_floor(self.hass, serial), self._param("HOLD_DISCHG_CUT_OFF_SOC_EOD")):
            if value is not None and 0 < value <= 60:
                return value
        return None

    def _off_grid_cutoff(self) -> dict[str, Any]:
        value = ha_eg4.off_grid_cutoff(self.hass, self.entry.data[CONF_INVERTERS][0])
        if value is None:
            value = self._param("HOLD_SOC_LOW_LIMIT_EPS_DISCHG")
        if value is None or not 0 <= value <= 90:
            return {"off_grid_cutoff": None, "off_grid_cutoff_source": "assumed"}
        return {"off_grid_cutoff": value, "off_grid_cutoff_source": "inverter"}

    def _settings(self) -> dict[str, Any]:
        data, opts = self.entry.data, self.entry.options
        pv_inputs = pv_inputs_for(data, opts)
        pack_count = int(opts.get(CONF_PACK_COUNT) or data.get(CONF_PACK_COUNT, 0))
        separate = option_or_data(opts, data, CONF_SHARED_BATTERY) is False and len(pv_inputs) > 1
        if separate and not all(i[CONF_PACK_COUNT] for i in pv_inputs):
            # Not asked yet: use what EG4 Web Monitor sees, if it adds up to the total
            seen = [(ha_eg4.battery_bank(self.hass, s) or {}).get("packs") for s in data.get(CONF_INVERTERS, [])]
            if len(seen) == len(pv_inputs) and all(seen) and sum(seen) == pack_count:
                pv_inputs = [{**i, CONF_PACK_COUNT: n} for i, n in zip(pv_inputs, seen)]
        return {
            "system_type": data.get(CONF_SYSTEM_TYPE),
            "parallel_count": int(data.get(CONF_PARALLEL_COUNT, 1)),
            "gridboss": data.get(CONF_GRIDBOSS, False),
            "shared_battery": option_or_data(opts, data, CONF_SHARED_BATTERY),
            "battery_kwh": option_or_data(opts, data, CONF_BATTERY_KWH),
            "pack_count": pack_count,
            "pack_discharge_a": option_or_data(opts, data, CONF_PACK_DISCHARGE_A),
            "cell_v_max": option_or_data(opts, data, CONF_CELL_V_MAX),
            "array_names": pv_inputs[0]["array_names"],
            "strings_per_input": pv_inputs[0]["strings_per_input"],
            "pv_inputs": pv_inputs,
            "mppt_limits_a": pv_inputs[0]["mppt_limits_a"],
            "pv_max_v": data.get(CONF_PV_MAX_V) or None,
            "output_ceiling_kw": data.get(CONF_OUTPUT_CEILING_KW) or None,
            "import_rate": option_or_data(opts, data, CONF_IMPORT_RATE),
            "export_credit": option_or_data(opts, data, CONF_EXPORT_CREDIT),
            "time_of_use": {
                "rates": option_or_data(opts, data, CONF_TOU_RATES),
                "holidays": option_or_data(opts, data, CONF_TOU_HOLIDAYS),
                "observed": option_or_data(opts, data, CONF_TOU_OBSERVED),
            } if option_or_data(opts, data, CONF_TIME_OF_USE) else None,
            "service_charge": data.get(CONF_SERVICE_CHARGE),
            "utility_name": data.get(CONF_UTILITY_NAME) or "your utility",
            "nominal_voltage": data.get(CONF_NOMINAL_VOLTAGE),
            "hv_watch": option_or_data(opts, data, CONF_HV_WATCH),
            "hv_act": option_or_data(opts, data, CONF_HV_ACT),
            "grid_protection": gridprot.interpret(self.grid_protection_raw, float(data.get(CONF_NOMINAL_VOLTAGE) or 240)),
            "known_issues": opts.get(OPT_KNOWN_ISSUES, ""),
            # From the EG4 Web Monitor integration when installed; otherwise the analyzer infers it
            "soc_floor": self._soc_floor(),
            **self._off_grid_cutoff(),
            "firmware": self.firmware,
            "firmware_changed": self.firmware_changed,
            "code_history": self.code_history,
            "temp_unit": opts.get(OPT_TEMP_UNIT)
            or ("f" if self.hass.config.units.temperature_unit == UnitOfTemperature.FAHRENHEIT else "c"),
            **{
                f"temp_{cls}_{level}": opts.get(f"temp_{cls}_{level}")
                for cls in TEMP_THRESHOLDS
                for level in ("watch", "act")
            },
        }

    async def _async_refresh_grid_protection(self, serial: str, *, force: bool = False) -> None:
        """Keep static grid-protection registers cached (30-day TTL) while keeping SOC cut-offs fresh."""
        now = dt_util.utcnow()
        cache_fresh = (
            not force
            and self.grid_protection_updated is not None
            and (now - self.grid_protection_updated) < GRID_PROT_CACHE_TTL
        )
        if not cache_fresh:
            try:
                raw = await self.client.async_read_grid_protection(serial)
            except Eg4Error as err:
                _LOGGER.debug("Grid-protection read failed: %s", err)
                return
            self.grid_protection_raw = {**self.grid_protection_raw, **raw}
            # Only a complete read is worth keeping for 30 days
            self.grid_protection_updated = (
                now if raw and self.client.last_read_complete else now - GRID_PROT_CACHE_TTL + GRID_PROT_RETRY
            )
            return
        # Static grid limits are cached; only refresh the 1 SOC block if HA entities don't already supply live cut-offs
        has_live_floor = bool(self.entry.options.get(OPT_FLOOR_ENTITY)) or ha_eg4.soc_floor(self.hass, serial) is not None
        has_live_cutoff = ha_eg4.off_grid_cutoff(self.hass, serial) is not None
        if has_live_floor and has_live_cutoff:
            return
        try:
            soc_raw = await self.client.async_read_grid_protection(serial, ranges=gridprot.SOC_READ_RANGES)
        except Eg4Error as err:
            _LOGGER.debug("SOC cut-off register refresh failed: %s", err)
            return
        if soc_raw:
            self.grid_protection_raw = {**self.grid_protection_raw, **soc_raw}

    async def _async_get_export(self, serial: str, start: date, end: date) -> bytes:
        """Download the log, but not twice for the same press and not while EG4 is refusing requests."""
        now = dt_util.utcnow()
        key = (serial, start, end)
        if (content := self._guard.reusable(key, now)) is not None:
            return content
        if until := self._guard.waiting_until(now):
            raise Eg4Error(
                f"EG4 refused the last request. Waiting until {dt_util.as_local(until):%H:%M} before asking again, "
                "because asking too often can lock an account out."
            )
        try:
            content = await self.client.async_download_export(serial, start, end)
        except Eg4AuthError:
            # Not saved: signing in again reloads the integration, and that should work straight away
            self._guard.refused(now)
            raise
        except (Eg4Error, TimeoutError) as err:
            self._guard.refused(now)
            await self._async_save()
            raise Eg4Error(str(err) or "EG4 did not answer in time") from err
        self._guard.answered(key, now, content)
        return content

    async def async_generate(
        self, period: str | None = None, end_date: date | None = None, trigger: str = "manual"
    ) -> None:
        # A second press while a report is being built would only queue the same download again
        if trigger == "manual" and self._lock.locked():
            return
        period = period or self.period
        end_date = end_date or self.end_date
        start, end = self.report_range(period, end_date)
        async with self._lock:
            self.running = True
            self._notify_listeners()
            previous = self.report
            had_error = self.error is not None
            try:
                serials = self.entry.data[CONF_INVERTERS]
                primary = serials[0]
                data_source = (self.entry.options.get(OPT_DATA_SOURCE, DATA_SOURCE_EXPORT) if self.client
                               else DATA_SOURCE_RECORDER)
                fw = ha_eg4.firmware(self.hass, primary)
                fw_changed = bool(fw and self.firmware and fw != self.firmware)
                if fw_changed:
                    today = dt_util.now()
                    self.firmware_changed = {
                        "from": self.firmware, "to": fw, "date": today.strftime("%b %d"), "on": today.date().isoformat()
                    }
                    # An update can reset the grid limits, so read them again even if this run can't
                    self.grid_protection_updated = None
                if fw:
                    self.firmware = fw
                if data_source == DATA_SOURCE_RECORDER:
                    # No extra EG4 requests: build rows from the history of EG4 Web Monitor's sensors
                    data = self.entry.data
                    live = analyzer.live_grid_volts(data) if analyzer.is_off_grid(data) else None
                    members = {
                        s: await recorder_source.async_fetch_rows(self.hass, s, start, end, live) for s in serials
                    }
                else:
                    # One download per inverter. Parallel inverters share their grid settings, so those are read once
                    members = {}
                    for serial in serials:
                        content = await self._async_get_export(serial, start, end)
                        members[serial] = await self.hass.async_add_executor_job(
                            analyzer.rows_from_files, [content], start, end
                        )
                    await self._async_refresh_grid_protection(primary, force=fw_changed)
                settings = self._settings()
                report = await self.hass.async_add_executor_job(parallel.build_report, members, settings, start, end)
                rendered = await self.hass.async_add_executor_job(
                    charts.render_all, report.pop("_chart_series", report.get("series")),
                    {**settings, **report.get("thresholds", {})},
                )
            except Exception as err:  # noqa: BLE001 - any failure becomes the red error state
                if isinstance(err, (Eg4Error, analyzer.AnalyzerError)):
                    _LOGGER.warning("EG4 report for %s..%s failed: %s", start, end, err)
                else:
                    _LOGGER.exception("Unexpected error in EG4 report for %s..%s", start, end)
                self.error = str(err) or type(err).__name__
                if isinstance(err, Eg4AuthError):
                    self.entry.async_start_reauth(self.hass)
                self.running = False
                self._notify_listeners()
                # One push when a run starts failing, not on every retry
                if not had_error:
                    await self._async_push("EG4 Solar Report failed", str(err))
                return

            report["period"] = period
            report["trigger"] = trigger
            report["data_source"] = data_source
            self.code_history = analyzer.merge_code_history(self.code_history, report.get("codes", []), dt_util.now().date())
            self.report = report
            self.charts = rendered
            self.charts_updated = dt_util.utcnow()
            self.error = None
            self.last_generated = dt_util.now()
            await self._async_save()
            self.running = False
            self._notify_listeners()

        old_ids = {f["id"] for f in (previous or {}).get("findings", [])}
        new_findings = [f for f in report["findings"] if f["id"] not in old_ids]
        self.hass.bus.async_fire(
            EVENT_REPORT_GENERATED,
            {
                "entry_id": self.entry.entry_id,
                "trigger": trigger,
                "period": period,
                "range": report["range"],
                "verdict": report["verdict"],
                "counts": report["counts"],
                "new_findings": new_findings,
            },
        )
        severities = self.entry.options.get(OPT_NOTIFY_SEVERITIES, [SEVERITY_ACT])
        pushed = [f for f in new_findings if f["severity"] in severities]
        if pushed:
            lines = [f"{f['severity'].upper()}: {f['title']}" for f in pushed]
            await self._async_push(
                f"EG4 Solar Report: {report['verdict']}", "\n".join(lines)
            )

    async def _async_push(self, title: str, message: str) -> None:
        target = (self.entry.options.get(OPT_NOTIFY_SERVICE) or "").strip()
        if not target or target == NOTIFY_NONE:
            return
        service = target.split(".", 1)[1] if target.startswith("notify.") else target
        data = {"title": title, "message": message}
        # Newer integrations offer a notify entity instead of an action of their own
        if not self.hass.services.has_service("notify", service) and self.hass.states.get(f"notify.{service}"):
            service, data = "send_message", {**data, "entity_id": f"notify.{service}"}
        try:
            await self.hass.services.async_call(
                "notify", service, data, blocking=False
            )
        except Exception as err:  # noqa: BLE001 - a bad notify target must not break the report
            _LOGGER.warning("Could not send EG4 report notification via %s: %s", target, err)

    @property
    def state(self) -> str | None:
        if self.error:
            return VERDICT_ERROR
        return self.report["verdict"] if self.report else None
