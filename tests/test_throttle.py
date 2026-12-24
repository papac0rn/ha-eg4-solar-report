"""The limits on how often the report asks EG4 for data."""
from __future__ import annotations

import asyncio
import importlib
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

throttle = importlib.import_module("eg4sr.throttle")

NOW = datetime(2026, 9, 26, 12, tzinfo=timezone.utc)
KEY = ("0000000000", date(2026, 9, 20), date(2026, 9, 26))
MIN = timedelta(minutes=1)


def test_the_same_report_again_reuses_the_download():
    guard = throttle.RequestGuard()
    assert guard.reusable(KEY, NOW) is None
    guard.answered(KEY, NOW, b"log")
    assert guard.reusable(KEY, NOW + 4 * MIN) == b"log"
    assert guard.reusable(KEY, NOW + 6 * MIN) is None
    assert guard.reusable((KEY[0], KEY[2], KEY[2]), NOW + MIN) is None


def test_each_refusal_in_a_row_waits_longer():
    guard, now, waits = throttle.RequestGuard(), NOW, []
    for _ in range(4):
        until = guard.refused(now)
        waits.append((until - now) // MIN)
        assert guard.waiting_until(until - MIN) == until and guard.waiting_until(until) is None
        now = until
    assert waits == [5, 30, 120, 120]
    guard.answered(KEY, now, b"log")
    assert guard.waiting_until(now) is None and guard.refused(now) == now + 5 * MIN


def test_a_refusal_days_later_starts_short_again():
    guard = throttle.RequestGuard()
    guard.refused(NOW)
    guard.refused(NOW + 10 * MIN)
    later = NOW + timedelta(days=3)
    assert guard.refused(later) == later + 5 * MIN


def test_a_restart_does_not_skip_the_wait():
    guard, again = throttle.RequestGuard(), throttle.RequestGuard()
    until = guard.refused(NOW)
    again.restore(guard.as_dict())
    assert again.waiting_until(NOW + MIN) == until and again.refusals == 1
    again.restore(None)
    fresh = throttle.RequestGuard()
    fresh.restore(fresh.as_dict())
    assert fresh.waiting_until(NOW) is None


def test_the_report_stops_asking_after_a_refusal():
    pytest.importorskip("homeassistant")
    try:
        coordinator = importlib.import_module("eg4sr.coordinator")
    except ImportError as err:
        pytest.skip(f"Home Assistant is only partly installed: {err}")
    asked, saved = [], []

    async def download(*key):
        asked.append(key)
        if len(asked) == 1:
            raise coordinator.Eg4Error("Export download failed: 429")
        return b"log"

    async def save():
        saved.append(1)

    manager = object.__new__(coordinator.ReportManager)
    manager._guard = throttle.RequestGuard()
    manager.client = SimpleNamespace(async_download_export=download)
    manager._async_save = save
    get = lambda: asyncio.run(manager._async_get_export(*KEY))  # noqa: E731
    with pytest.raises(coordinator.Eg4Error, match="429"):
        get()
    with pytest.raises(coordinator.Eg4Error, match="Waiting until"):
        get()
    assert len(asked) == 1 and saved
    manager._guard.retry_at = None
    assert get() == b"log" and get() == b"log"
    assert len(asked) == 2
