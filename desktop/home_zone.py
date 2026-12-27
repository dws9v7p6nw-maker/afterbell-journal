"""The journal's time zone: every date and time in the journal is the clock time there.

It is saved in journal.db (Database applies it on opening), so a copy of the journal opened on another PC still means
the same moments. A new journal starts on this PC's own zone; View > Time zone… changes it while nothing is logged yet.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from PySide6.QtCore import QTimeZone

ZONE_NAMES = {
    "Australia/Sydney": "Sydney time", "UTC": "UTC", "America/New_York": "New York time",
    "America/Chicago": "Chicago time (CME)", "Europe/London": "London time", "Europe/Berlin": "Central European time",
    "Asia/Singapore": "Singapore time", "Asia/Tokyo": "Tokyo time", "America/Los_Angeles": "Los Angeles time",
}
_REGIONS = ("Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific")

_zone: ZoneInfo | None = None


@lru_cache(maxsize=1)
def choices() -> list[str]:
    """Every zone that can be chosen: a city's, or UTC."""
    return sorted(n for n in available_timezones() if n == "UTC" or n.split("/")[0] in _REGIONS and "/" in n)


def pc_zone() -> str:
    """This PC's own zone. Some of Windows' zones have no city ("UTC-11", or one newer than Qt): then it is one with this
    PC's clock, now and half a year on. UTC when there is none. (The first-run window shows it, to be changed.)"""
    found = bytes(QTimeZone.systemTimeZoneId()).decode()
    if found in choices():
        return found
    now = datetime.now(timezone.utc)

    def clock(zone: ZoneInfo | None) -> list[timedelta]:
        return [(now + timedelta(days=days)).astimezone(zone).utcoffset() for days in (0, 182)]
    here = clock(None)
    return next((z for z in sorted(choices(), key=lambda z: z != "UTC") if clock(ZoneInfo(z)) == here), "UTC")


def use(zone: str):
    """Makes `zone` the journal's. ValueError when its rules aren't known: a time is never converted on a guess."""
    global _zone
    if zone not in choices():
        raise ValueError(f"the time zone “{zone}” isn’t known on this PC")
    _zone = ZoneInfo(zone)


def info() -> ZoneInfo:
    if _zone is None:
        use(pc_zone())
    return _zone


def name() -> str:
    return info().key


def label(zone: str = "") -> str:
    """'Australia/Sydney' -> 'Sydney time', 'Australia/Perth' -> 'Perth time' (default: the journal's own zone)."""
    zone = zone or name()
    return ZONE_NAMES.get(zone) or (f"{zone.split('/')[-1].replace('_', ' ')} time" if "/" in zone else zone)


def now() -> datetime:
    """The time now on the journal's clock (naive, like every time it stores)."""
    return datetime.now(info()).replace(tzinfo=None)


def today() -> date:
    return now().date()
