from datetime import date, datetime, timezone, timedelta
from uuid import uuid4
import logging
import time
import pytest
from app.providers.yahoo import yahoo_daily_record
from app.validation import InvalidMarketData

def make(**kwargs):
    base = dict(instrument_id=str(uuid4()), session_date=date(2025, 1, 2),
                currency="USD", open=10, high=12, low=9, close=11, volume=123,
                observed_at=datetime(2026, 11, 14, tzinfo=timezone.utc))
    base.update(kwargs)
    return yahoo_daily_record(**base)

def test_historical_yahoo_uses_observation_not_candle_date():
    row = make()
    assert row.first_available_at.year == 2026
    assert row.published_at == row.first_available_at

def test_reject_future_observation():
    with pytest.raises(InvalidMarketData):
        make(observed_at=datetime.now(timezone.utc) + timedelta(days=1))

def test_reject_publication_after_observation():
    with pytest.raises(InvalidMarketData):
        make(published_at=datetime(2026, 11, 15, tzinfo=timezone.utc))


def test_future_observation_rejection_logs_exact_temporal_values(caplog):
    validator_now = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
    observed_at = validator_now + timedelta(microseconds=7)
    provider_timestamp = "2026-12-04T00:00:00-05:00"
    with caplog.at_level(logging.ERROR, logger="app.providers.yahoo"):
        with pytest.raises(InvalidMarketData, match="future observed_at"):
            yahoo_daily_record(
                instrument_id=str(uuid4()), session_date=date(2026, 12, 4), currency="USD",
                open=10, high=12, low=9, close=11, volume=100,
                observed_at=observed_at, validation_time=validator_now,
                symbol="CVS", mic="XNYS", provider_timestamp=provider_timestamp,
                operation_started_ns=time.monotonic_ns() - 3_000,
            )
    assert "symbol=CVS" in caplog.text
    assert "mic=XNYS" in caplog.text
    assert f"raw_provider_timestamp={provider_timestamp}" in caplog.text
    assert f"observed_at={observed_at.isoformat()}" in caplog.text
    assert f"validator_now_utc={validator_now.isoformat()}" in caplog.text
    assert "delta_us=7" in caplog.text
    assert "monotonic_duration_us=" in caplog.text
