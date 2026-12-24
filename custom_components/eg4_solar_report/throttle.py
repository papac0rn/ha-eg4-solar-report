"""Keeps the report from asking EG4 for more than it needs. Plain Python, no Home Assistant imports.

EG4 doesn't publish a request limit, but owners report being locked out for hours after too many requests. So a log
that was just downloaded is used again, and each refusal in a row makes the report wait longer before asking again.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

PAUSES = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2))
# A refusal this long after the last pause ended starts again with the shortest pause
FORGET_AFTER = timedelta(days=1)
# Generating the same days again within this time uses the log already downloaded
REUSE_FOR = timedelta(minutes=5)

Key = tuple[str, date, date]


class RequestGuard:
    """Remembers the latest downloads, and when EG4 may be asked again after a refusal."""

    def __init__(self) -> None:
        self.retry_at: datetime | None = None
        self.refusals = 0
        self._recent: dict[Key, tuple[datetime, bytes]] = {}

    def reusable(self, key: Key, now: datetime) -> bytes | None:
        self._recent = {k: v for k, v in self._recent.items() if timedelta(0) <= now - v[0] < REUSE_FOR}
        return self._recent[key][1] if key in self._recent else None

    def waiting_until(self, now: datetime) -> datetime | None:
        return self.retry_at if self.retry_at and now < self.retry_at else None

    def refused(self, now: datetime) -> datetime:
        if self.retry_at and now - self.retry_at > FORGET_AFTER:
            self.refusals = 0
        self.retry_at = now + PAUSES[min(self.refusals, len(PAUSES) - 1)]
        self.refusals += 1
        return self.retry_at

    def answered(self, key: Key, now: datetime, content: bytes) -> None:
        self.retry_at, self.refusals = None, 0
        self._recent[key] = (now, content)

    def as_dict(self) -> dict[str, Any]:
        """What has to survive a restart, so restarting doesn't skip a pause."""
        return {"retry_at": self.retry_at.isoformat() if self.retry_at else None, "refusals": self.refusals}

    def restore(self, saved: dict[str, Any] | None) -> None:
        if saved and saved.get("retry_at"):
            self.retry_at = datetime.fromisoformat(saved["retry_at"])
            self.refusals = int(saved.get("refusals") or 1)
