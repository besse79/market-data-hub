"""Normalize daily Yahoo Finance candles as unverified observations.

Yahoo's historical candles do not establish when a record was first available.
Observation time is not proof of original Yahoo publication time.\nThe ingestion layer MUST keep these rows staged_unverified.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
import logging
import time
from app.ingestion import normalize_bar
from app.validation import InvalidMarketData

LOG = logging.getLogger(__name__)


def _delta_microseconds(delta):
    return delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds

def yahoo_daily_record(*, instrument_id: str, session_date: date,
                       currency: str, open, high, low, close, volume,
                       observed_at: datetime, published_at: datetime | None = None,
                       validation_time: datetime | None = None,
                       symbol: str | None = None, mic: str | None = None,
                       provider_timestamp: str | None = None,
                       operation_started_ns: int | None = None):
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise InvalidMarketData("observed_at must be timezone-aware")
    validator_now = validation_time if validation_time is not None else datetime.now(timezone.utc)
    if validator_now.tzinfo is None or validator_now.utcoffset() is None:
        raise InvalidMarketData("validation_time must be timezone-aware")
    validator_now = validator_now.astimezone(timezone.utc)
    if observed_at > validator_now:
        duration_us = None
        if operation_started_ns is not None:
            duration_us = (time.monotonic_ns() - operation_started_ns) // 1_000
        LOG.error(
            "future Yahoo observation rejected symbol=%s mic=%s session_date=%s "
            "raw_provider_timestamp=%s raw_published_at=%s observed_at=%s "
            "validator_now_utc=%s delta_us=%d monotonic_duration_us=%s",
            symbol, mic, session_date, provider_timestamp, published_at,
            observed_at.isoformat(), validator_now.isoformat(),
            _delta_microseconds(observed_at - validator_now), duration_us,
        )
        raise InvalidMarketData("future observed_at")
    if published_at is None:
        # Do not infer historical publication time from a candle date.
        published_at = observed_at
    if published_at.tzinfo is None or published_at.utcoffset() is None:
        raise InvalidMarketData("published_at must be timezone-aware")
    if published_at > observed_at:
        duration_us = None
        if operation_started_ns is not None:
            duration_us = (time.monotonic_ns() - operation_started_ns) // 1_000
        LOG.error(
            "Yahoo publication after observation rejected symbol=%s mic=%s session_date=%s "
            "raw_provider_timestamp=%s raw_published_at=%s observed_at=%s "
            "validator_now_utc=%s delta_us=%d monotonic_duration_us=%s",
            symbol, mic, session_date, provider_timestamp, published_at.isoformat(),
            observed_at.isoformat(), validator_now.isoformat(),
            _delta_microseconds(published_at - observed_at), duration_us,
        )
        raise InvalidMarketData("published_at after observation")
    return normalize_bar(dict(
        instrument_id=instrument_id, session_date=session_date.isoformat(),
        provider="yahoo", currency=currency, open=str(Decimal(str(open))),
        high=str(Decimal(str(high))), low=str(Decimal(str(low))),
        close=str(Decimal(str(close))), volume=volume,
        published_at=published_at.isoformat(),
        first_available_at=observed_at.isoformat(),
    ), validation_time=validator_now)
