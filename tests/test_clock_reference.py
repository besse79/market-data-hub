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


def test_real_ingestion_timestamp_after_clock_recovery(monkeypatch):
    from unittest.mock import Mock
    observed = datetime(2026, 12, 11, 13, 11, 53, tzinfo=timezone.utc)
    actual = observed + timedelta(milliseconds=9)
    readings = iter([observed - timedelta(milliseconds=390), actual])
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(readings)
    monkeypatch.setattr(ingestion, 'datetime', Clock)
    monkeypatch.setattr(ingestion, 'time', Mock(monotonic=Mock(return_value=1)))
    db = Mock()
    db.scalars.return_value.all.return_value = []
    raw = dict(instrument_id=str(uuid4()), session_date="2026-12-10", provider="yahoo",
               currency="EUR", open=10, high=11, low=9, close=10, volume=10,
               published_at=observed.isoformat(), first_available_at=observed.isoformat())
    assert ingestion.import_bar(db, raw, validation_time=observed) == 'created'
    row = db.add.call_args.args[0]
    assert row.ingested_at == actual
    assert row.published_at == row.first_available_at == observed
    assert row.quality_status == 'staged_unverified'


def test_persistent_rewind_blocks_ingestion(monkeypatch):
    from unittest.mock import Mock
    import pytest
    observed = datetime(2026, 12, 11, 13, 11, 53, tzinfo=timezone.utc)
    clock = Mock(now=Mock(return_value=observed - timedelta(seconds=3)))
    monkeypatch.setattr(ingestion, 'datetime', clock)
    monkeypatch.setattr(ingestion, 'time', Mock(monotonic=Mock(side_effect=[0, 2.01])))
    with pytest.raises(ingestion.IngestionClockRewind, match="ingestion clock"):
        ingestion._ingestion_time(observed)


def test_rewind_retry_is_bounded_and_only_for_local_clock(monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace
    ident = SimpleNamespace(instrument_id=uuid4(), symbol="TEST", currency="EUR", mic="XPAR")
    for exc, recover, calls in [
        (ingestion.IngestionClockRewind("rewind"), True, 2),
        (ingestion.IngestionClockRewind("rewind"), False, 2),
        (ingestion.InvalidMarketData("future first availability"), False, 1),
    ]:
        db = Mock()
        fetch = Mock(side_effect=[exc, {"created": 1} if recover else exc])
        wait = Mock()
        monkeypatch.setattr(collector, "collect_one", fetch)
        monkeypatch.setattr(collector, "time", Mock(sleep=wait))
        result = collector.collect_checkpoint(
            db, ident, start=date(2026, 12, 8), end=date(2026, 12, 15),
            dry_run=False, retry_delay=3)
        assert fetch.call_count == calls
        assert wait.call_count == calls - 1
        assert db.rollback.call_count == calls - int(recover)
        assert db.commit.call_count == int(recover)
        assert bool(result.get("error")) != recover
        assert len(result["attempt_errors"]) == calls - int(recover)
