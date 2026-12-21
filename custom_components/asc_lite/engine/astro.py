"""Astro-based open/close decisions for the ASC Lite rule engine."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, time, timedelta
from typing import Any

from .state import StateSnapshot
from .types import Decision

_LOGGER = logging.getLogger(__name__)

ASTRO_EVENING_CLOSE_RULE_ID = "R-ASTRO-001"
ASTRO_MORNING_OPEN_RULE_ID = "R-ASTRO-002"
ASTRO_EVENING_CLOSE_REASON = "ASTRO_EVENING_CLOSE"
ASTRO_MORNING_OPEN_REASON = "ASTRO_MORNING_OPEN"
_DEFAULT_MORNING_OPEN_GRACE_MINUTES = 10
_DEFAULT_EVENING_CLOSE_GRACE_MINUTES = 10


def evaluate_astro_rule(
    cover_id: str,
    snapshot: StateSnapshot,
    *,
    sun_entity_id: str,
    close_elevation: float = -6.0,
    open_elevation: float = 0.0,
    close_position: int | float = 0,
    open_position: int | float = 100,
    current_position: int | float | None = None,
    valid_cover_ids: set[str] | None = None,
    presence_entity_id: str | None = None,
    presence_home_values: set[str] | tuple[str, ...] | None = None,
    presence_blocks_morning_open_for: set[str] | None = None,
    current_datetime: datetime | None = None,
    morning_open_grace_minutes: int = _DEFAULT_MORNING_OPEN_GRACE_MINUTES,
    evening_close_grace_minutes: int = _DEFAULT_EVENING_CLOSE_GRACE_MINUTES,
    morning_open_weekend_time: str | None = None,
) -> Decision | None:
    """Return an astro close/open decision based on sunrise and sunset windows.

    For morning open on kids' shutters, presence can block the action.
    When presence=home and cover is a kid's shutter, astro morning open is blocked.
    """
    if valid_cover_ids is not None and cover_id not in valid_cover_ids:
        _LOGGER.debug("ASC Lite astro skipped: cover=%s not in valid_cover_ids", cover_id)
        return None

    if _is_within_evening_window(
        snapshot,
        sun_entity_id,
        current_datetime=current_datetime,
        evening_close_grace_minutes=evening_close_grace_minutes,
    ):
        _LOGGER.debug(
            "ASC Lite astro evening close: cover=%s close_position=%s",
            cover_id,
            close_position,
        )
        return Decision(
            rule_id=ASTRO_EVENING_CLOSE_RULE_ID,
            reason_code=ASTRO_EVENING_CLOSE_REASON,
            target_position=int(close_position),
        )

    if not _is_within_morning_window(
        snapshot,
        sun_entity_id,
        current_datetime=current_datetime,
        morning_open_grace_minutes=morning_open_grace_minutes,
        morning_open_weekend_time=morning_open_weekend_time,
    ):
        _LOGGER.debug(
            "ASC Lite astro morning open skipped: cover=%s current_datetime=%s grace_minutes=%s reason=outside_morning_window",
            cover_id,
            current_datetime,
            morning_open_grace_minutes,
        )
        return None

    # Check presence blocker for kids' morning open
    if (
        presence_entity_id is not None
        and presence_blocks_morning_open_for is not None
        and cover_id in presence_blocks_morning_open_for
    ):
        if _is_presence_home(snapshot, presence_entity_id, presence_home_values):
            _LOGGER.debug(
                "ASC Lite astro morning open blocked by presence: cover=%s presence_entity=%s",
                cover_id,
                presence_entity_id,
            )
            return None

    _LOGGER.debug(
        "ASC Lite astro morning open: cover=%s open_position=%s",
        cover_id,
        open_position,
    )
    return Decision(
        rule_id=ASTRO_MORNING_OPEN_RULE_ID,
        reason_code=ASTRO_MORNING_OPEN_REASON,
        target_position=int(open_position),
    )

    return None


def _is_within_morning_window(
    snapshot: StateSnapshot,
    sun_entity_id: str,
    *,
    current_datetime: datetime | None,
    morning_open_grace_minutes: int,
    morning_open_weekend_time: str | None,
) -> bool:
    """Allow morning-open from weekend fixed time or sunrise through grace minutes."""
    if current_datetime is None:
        return False

    if morning_open_grace_minutes < 0:
        morning_open_grace_minutes = 0

    sunrise_anchor = morning_anchor_for_today(
        snapshot, sun_entity_id, current_datetime, morning_open_weekend_time
    )
    if sunrise_anchor is None:
        return False

    current_datetime, sunrise_anchor = _align_timezones(current_datetime, sunrise_anchor)
    cutoff = sunrise_anchor + timedelta(minutes=morning_open_grace_minutes)
    return sunrise_anchor <= current_datetime <= cutoff


def _align_timezones(first: datetime, second: datetime) -> tuple[datetime, datetime]:
    if first.tzinfo is None and second.tzinfo is not None:
        first = first.replace(tzinfo=second.tzinfo)
    elif first.tzinfo is not None and second.tzinfo is None:
        second = second.replace(tzinfo=first.tzinfo)
    return first, second


def morning_anchor_for_today(
    snapshot: StateSnapshot,
    sun_entity_id: str,
    current_datetime: datetime,
    morning_open_weekend_time: str | None,
) -> datetime | None:
    """Use exactly the same morning anchor as the astro decision window."""
    weekend = _resolve_weekend_morning_anchor(current_datetime, morning_open_weekend_time)
    if weekend is not None:
        return weekend
    rising = _read_next_rising(snapshot, sun_entity_id)
    if rising is None:
        return None
    current_datetime, rising = _align_timezones(current_datetime, rising)
    return rising - timedelta(days=1) if rising - current_datetime > timedelta(hours=12) else rising


def next_morning_anchor(
    snapshot: StateSnapshot,
    sun_entity_id: str,
    after: datetime,
    morning_open_weekend_time: str | None,
) -> datetime | None:
    """Return the next known individual morning anchor, never guessing a sunrise."""
    rising = _read_next_rising(snapshot, sun_entity_id)
    if rising is not None:
        after, rising = _align_timezones(after, rising)
        rising = rising.astimezone(after.tzinfo) if after.tzinfo is not None else rising
    for offset in range(3):
        day = after + timedelta(days=offset)
        weekend = _resolve_weekend_morning_anchor(day, morning_open_weekend_time)
        if weekend is not None:
            candidate = weekend
        elif rising is not None and rising.date() == day.date():
            candidate = rising
        elif offset == 0 and rising is not None and rising.date() > day.date():
            continue
        else:
            return None
        if candidate > after:
            return candidate
    return None


def _resolve_weekend_morning_anchor(
    current_datetime: datetime,
    morning_open_weekend_time: str | None,
) -> datetime | None:
    """Return today's weekend morning anchor if a fixed weekend time is configured."""
    if morning_open_weekend_time is None:
        return None

    if current_datetime.weekday() < 5:
        return None

    parsed_time = _parse_hhmm(morning_open_weekend_time)
    if parsed_time is None:
        _LOGGER.warning(
            "ASC Lite astro ignored invalid weekend morning time: value=%s",
            morning_open_weekend_time,
        )
        return None

    return datetime.combine(current_datetime.date(), parsed_time, tzinfo=current_datetime.tzinfo)


def _is_within_evening_window(
    snapshot: StateSnapshot,
    sun_entity_id: str,
    *,
    current_datetime: datetime | None,
    evening_close_grace_minutes: int,
) -> bool:
    """Allow evening-close from sunset through sunset plus grace minutes."""
    if current_datetime is None:
        return False

    if evening_close_grace_minutes < 0:
        evening_close_grace_minutes = 0

    next_rising = _read_next_rising(snapshot, sun_entity_id)
    if next_rising is not None:
        if current_datetime.tzinfo is None and next_rising.tzinfo is not None:
            current_datetime = current_datetime.replace(tzinfo=next_rising.tzinfo)
        if current_datetime.tzinfo is not None and next_rising.tzinfo is None:
            next_rising = next_rising.replace(tzinfo=current_datetime.tzinfo)

        sunrise_anchor = next_rising
        if current_datetime > next_rising or (next_rising - current_datetime) > timedelta(hours=12):
            sunrise_anchor = next_rising - timedelta(days=1)

        if current_datetime < sunrise_anchor:
            return False

    next_setting = _read_next_setting(snapshot, sun_entity_id)
    if next_setting is None:
        return False

    if current_datetime.tzinfo is None and next_setting.tzinfo is not None:
        current_datetime = current_datetime.replace(tzinfo=next_setting.tzinfo)
    if current_datetime.tzinfo is not None and next_setting.tzinfo is None:
        next_setting = next_setting.replace(tzinfo=current_datetime.tzinfo)

    sunset_anchor = next_setting
    # After sunset, HA's next_setting usually points to tomorrow.
    if (next_setting - current_datetime) > timedelta(hours=12):
        sunset_anchor = next_setting - timedelta(days=1)

    cutoff = sunset_anchor + timedelta(minutes=evening_close_grace_minutes)
    return sunset_anchor <= current_datetime <= cutoff


def _read_next_rising(snapshot: StateSnapshot, sun_entity_id: str) -> datetime | None:
    """Read sunrise anchor timestamp from snapshot sun payload."""
    value = snapshot.get(sun_entity_id)
    if not isinstance(value, Mapping):
        return None

    return _read_sun_timestamp(value, "next_dawn", "next_rising")


def _read_next_setting(snapshot: StateSnapshot, sun_entity_id: str) -> datetime | None:
    """Read sunset anchor timestamp from snapshot sun payload."""
    value = snapshot.get(sun_entity_id)
    if not isinstance(value, Mapping):
        return None

    return _read_sun_timestamp(value, "next_dusk", "next_setting")


def _read_sun_timestamp(value: Mapping[str, Any], *keys: str) -> datetime | None:
    """Return first parseable datetime found under one of the provided keys."""
    for key in keys:
        raw_value = value.get(key)
        parsed = _parse_timestamp(raw_value)
        if parsed is not None:
            return parsed
    return None


def _parse_timestamp(raw_value: Any) -> datetime | None:
    """Parse datetime values from native datetime or ISO-formatted strings."""
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value
    if isinstance(raw_value, str):
        candidate = raw_value.strip()
        if not candidate:
            return None
        try:
            return datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _parse_hhmm(raw_value: str) -> time | None:
    """Parse HH:MM 24h time values."""
    try:
        return time.fromisoformat(raw_value)
    except ValueError:
        return None


def _read_elevation(snapshot: StateSnapshot, sun_entity_id: str) -> float | None:
    """Read an elevation value from a direct float, a dict, or a nested state."""
    value = snapshot.get(sun_entity_id)
    if value is None:
        return None
    if isinstance(value, Mapping):
        for key in ("elevation", "sun_elevation", "altitude"):
            nested = value.get(key)
            if nested is not None:
                return _to_float(nested)
    if isinstance(value, (int, float)):
        return float(value)
    return _to_float(value)


def _is_presence_home(
    snapshot: StateSnapshot,
    presence_entity_id: str,
    home_values: set[str] | tuple[str, ...] | None = None,
) -> bool:
    """Check if presence entity indicates home state."""
    raw_value = snapshot.get(presence_entity_id)
    if raw_value is None:
        return False

    normalized = _normalize_state(raw_value)
    home = {"home", "on", "present"} if home_values is None else {str(value).lower() for value in home_values}
    return normalized in home


def _to_float(value: Any) -> float | None:
    """Coerce a value to float when it is numeric or string-parsable."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return float(stripped)
        except ValueError:
            return None
    return None


def _normalize_state(value: Any) -> str:
    """Normalize yes/no style state values to a lowercase string."""
    if isinstance(value, str):
        return value.strip().lower()
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value).strip().lower()
