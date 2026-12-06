from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from app import collector, ingestion
from app.providers import yahoo


def test_wall_clock_rewind_between_collector_and_yahoo_uses_one_reference(monkeypatch):
    before_fetch = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
    observed_at = before_fetch + timedelta(microseconds=5)
    validator_clock_after_rewind = observed_at - timedelta(microseconds=1)

    class CollectorClock(datetime):
        readings = [before_fetch, observed_at]

        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return cls.readings.pop(0)

    class RewoundClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return validator_clock_after_rewind

    monkeypatch.setattr(collector, "datetime", CollectorClock)
    monkeypatch.setattr(yahoo, "datetime", RewoundClock)
    monkeypatch.setattr(ingestion, "datetime", RewoundClock)
    monkeypatch.setattr(collector, "import_bar", lambda *a, **k: "created")
    session = date(2026, 12, 4)
    candle = {"Open": 10, "High": 12, "Low": 9, "Close": 11, "Volume": 100}

    result = collector.collect_one(
        object(), instrument_id=uuid4(), symbol="CLOCK.TEST", mic="XNYS", currency="USD",
        start=session, end=session + timedelta(days=1),
        fetch=lambda *args: [(session, candle)],
    )

    assert result == {"created": 1, "revised": 0, "unchanged": 0}
