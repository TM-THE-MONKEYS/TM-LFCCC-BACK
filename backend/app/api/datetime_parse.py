"""Shared ISO / YYYY-MM-DD query-param parsing for list filters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.exceptions import UnprocessableError


def parse_iso_dt(raw: str | None, *, end_of_day: bool = False) -> datetime | None:
    """Parse YYYY-MM-DD or ISO 8601 into a timezone-aware UTC datetime.

    A bare date is a calendar day in APP_TIMEZONE (the bazaar's local day), not
    in UTC: otherwise sales made after 21:00 in São Paulo would fall on the
    next day's filter.
    """
    if raw is None or not raw.strip():
        return None
    value = raw.strip()
    try:
        if len(value) == 10 and value[4] == "-" and value[7] == "-":
            tz = ZoneInfo(get_settings().APP_TIMEZONE)
            local = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=tz)
            if end_of_day:
                # Last millisecond of the local day (DST-safe: next local midnight - 1 ms).
                next_midnight = local + timedelta(days=1)
                return next_midnight.astimezone(UTC) - timedelta(milliseconds=1)
            return local.astimezone(UTC)
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except ValueError as exc:
        raise UnprocessableError(f"Data inválida: '{raw}'. Use YYYY-MM-DD ou ISO 8601.") from exc
