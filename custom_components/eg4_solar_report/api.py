"""EG4 Monitor Center access through pylxpweb.

This is unofficial access. EG4 publishes no API, so it may break if EG4 changes their site.
pylxpweb is the same library the EG4 Web Monitor integration uses; the manifest requirement is kept
compatible with its pin so both can be installed together.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any

import aiohttp
from pylxpweb import LuxpowerClient
from pylxpweb.exceptions import LuxpowerAuthError, LuxpowerError

_LOGGER = logging.getLogger(__name__)

# Device type 9 is a GridBOSS/MID controller, which has no inverter export
DEVICE_TYPE_GRIDBOSS = 9
# The server returns at most 10 day-sheets from the start date
MAX_EXPORT_DAYS = 10
XLS_SIGNATURE = b"\xd0\xcf\x11\xe0"
# Nominal voltage of a 16-cell LiFePO4 pack, for Ah -> kWh
NOMINAL_PACK_V = 51.2


class Eg4Error(Exception):
    """Monitor Center request failed."""


class Eg4AuthError(Eg4Error):
    """Login was rejected."""


class Eg4MonitorClient:
    def __init__(
        self, session: aiohttp.ClientSession, base_url: str, username: str, password: str
    ) -> None:
        # Stray spaces from copy-paste are a common cause of a rejected login
        self._client = LuxpowerClient(username.strip(), password, base_url=base_url, session=session)
        # False when part of the last grid-protection read failed
        self.last_read_complete = True

    async def async_login(self) -> None:
        try:
            await self._client.login()
        except LuxpowerAuthError as err:
            raise Eg4AuthError(str(err) or "Login rejected") from err
        except LuxpowerError as err:
            # A bad login comes back as HTTP 200 with a LOGIN_ERROR_* code, which pylxpweb reports as an API error
            if "LOGIN_ERROR" in str(err):
                raise Eg4AuthError(str(err)) from err
            raise Eg4Error(str(err)) from err

    async def async_get_plants(self) -> list[dict[str, Any]]:
        try:
            resp = await self._client.plants.get_plants(rows=50)
        except LuxpowerAuthError as err:
            raise Eg4AuthError(str(err)) from err
        except LuxpowerError as err:
            raise Eg4Error(str(err)) from err
        return [{"plant_id": str(p.plantId), "name": p.name or str(p.plantId)} for p in resp.rows]

    async def async_get_inverters(self, plant_id: str) -> list[dict[str, Any]]:
        try:
            resp = await self._client.devices.get_devices(int(plant_id))
        except LuxpowerAuthError as err:
            raise Eg4AuthError(str(err)) from err
        except LuxpowerError as err:
            raise Eg4Error(str(err)) from err
        return [
            {"serial": d.serialNum, "model": d.deviceTypeText or ""}
            for d in resp.rows
            if d.serialNum and d.deviceType != DEVICE_TYPE_GRIDBOSS
        ]

    async def async_get_battery(self, serial: str) -> dict[str, Any] | None:
        """Battery bank size from the BMS: full capacity in Ah, pack count, and kWh at the nominal 51.2 V.

        Used to pre-fill setup; returns None when the bank doesn't report a believable capacity.
        """
        try:
            info = await self._client.devices.get_battery_info(serial)
        except LuxpowerError as err:
            _LOGGER.debug("Battery info unavailable for setup pre-fill: %s", err)
            return None
        modules = [m for m in info.batteryArray if not m.lost]
        ah = info.fullCapacity or sum(m.currentFullCapacity for m in modules) or None
        packs = info.totalNumber or len(info.batteryArray) or None
        if not ah or not 20 <= ah <= 20000:
            return {"ah": None, "packs": packs, "kwh": None}
        return {"ah": ah, "packs": packs, "kwh": round(ah * NOMINAL_PACK_V / 1000, 1), "source": "Monitor Center BMS"}

    async def async_download_export(self, serial: str, start: date, end: date) -> bytes:
        """Return the .xls data export for one inverter, one sheet per day (at most 10 days)."""
        if (end - start).days + 1 > MAX_EXPORT_DAYS:
            raise Eg4Error(f"An export covers at most {MAX_EXPORT_DAYS} days")
        try:
            content = await self._client.export.export_data(
                serial, start.isoformat(), end.isoformat() if end != start else None
            )
        except LuxpowerAuthError as err:
            raise Eg4AuthError(str(err)) from err
        except LuxpowerError as err:
            raise Eg4Error(f"Export download failed: {err}") from err
        # An expired session or server error answers with an HTML page instead of the workbook
        if not content.startswith(XLS_SIGNATURE):
            raise Eg4Error("The Monitor Center did not return an .xls export")
        return content

    async def async_read_grid_protection(
        self, serial: str, ranges: tuple[tuple[int, int], ...] | None = None
    ) -> dict[str, Any]:
        """Read the inverter's grid-protection parameters (read-only; this client never writes).

        Returns only the names in gridprot.KEYS that the inverter reports; families differ, so any can be missing.
        Pass `ranges=gridprot.SOC_READ_RANGES` to refresh only the SOC cut-off block.
        A failed read returns {} and the report falls back to assumed limits.
        """
        from .gridprot import KEYS, READ_RANGES

        found: dict[str, Any] = {}
        self.last_read_complete = True
        for start, count in (ranges or READ_RANGES):
            try:
                resp = await self._client.api.control.read_parameters(serial, start, count)
            except LuxpowerAuthError as err:
                raise Eg4AuthError(str(err)) from err
            except (LuxpowerError, aiohttp.ClientError, TimeoutError, ValueError) as err:
                _LOGGER.debug("Grid-protection read %s+%s failed: %s", start, count, err)
                self.last_read_complete = False
                continue
            params = getattr(resp, "parameters", None) or {}
            found.update({k: v for k, v in params.items() if k in KEYS})
        return found

    async def async_close(self) -> None:
        # The HA-managed session is closed by HA; this only drops the client's own state
        try:
            await self._client.close()
        except LuxpowerError:
            pass
