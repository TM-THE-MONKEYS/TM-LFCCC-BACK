"""Unit tests for shared ISO date query parsing."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.api.datetime_parse import parse_iso_dt
from app.exceptions import UnprocessableError


def test_parse_none_returns_none():
    assert parse_iso_dt(None) is None
    assert parse_iso_dt("  ") is None


def _tz(monkeypatch, name: str) -> None:
    monkeypatch.setattr(
        "app.api.datetime_parse.get_settings",
        lambda: type("S", (), {"APP_TIMEZONE": name})(),
    )


def test_parse_date_only_is_local_day_start_in_utc(monkeypatch):
    _tz(monkeypatch, "America/Sao_Paulo")
    dt = parse_iso_dt("2026-11-08")
    assert dt is not None
    assert dt.tzinfo == UTC
    # 00:00 em São Paulo (UTC-3) = 03:00 UTC
    assert dt == datetime(2026, 11, 8, 3, 0, tzinfo=UTC)


def test_parse_date_only_end_of_day_is_local(monkeypatch):
    _tz(monkeypatch, "America/Sao_Paulo")
    end = parse_iso_dt("2026-11-08", end_of_day=True)
    assert end is not None
    assert end.tzinfo == UTC
    local = end.astimezone(ZoneInfo("America/Sao_Paulo"))
    assert (local.day, local.hour, local.minute, local.second) == (8, 23, 59, 59)
    # Venda às 22:30 locais do dia 8 (01:30 UTC do dia 9) entra no filtro do dia 8...
    start = parse_iso_dt("2026-11-08")
    assert start is not None
    assert start <= datetime(2026, 11, 9, 1, 30, tzinfo=UTC) <= end
    # ...e uma às 22:30 locais do dia 7 (01:30 UTC do dia 8) não entra.
    assert not start <= datetime(2026, 11, 8, 1, 30, tzinfo=UTC)


def test_parse_date_only_with_utc_timezone_keeps_utc_day(monkeypatch):
    _tz(monkeypatch, "UTC")
    assert parse_iso_dt("2026-11-08") == datetime(2026, 11, 8, tzinfo=UTC)


def test_parse_iso_with_z():
    dt = parse_iso_dt("2026-11-08T12:30:00Z")
    assert dt is not None
    assert dt.hour == 12
    assert dt.minute == 30


def test_parse_invalid_raises():
    with pytest.raises(UnprocessableError):
        parse_iso_dt("not-a-date")
