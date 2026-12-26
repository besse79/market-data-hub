"""PostgreSQL-backed integration tests. CI supplies DATABASE_URL and Alembic schema."""
import os
from datetime import datetime, timezone
from uuid import uuid4
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.ingestion import import_bar
from app.models import Bar, Instrument
from app.validation import InvalidMarketData

@pytest.fixture
def db():
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL required for integration tests")
    engine = create_engine(url)
    with engine.connect() as conn:
        trans = conn.begin()
        with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
            yield session
            session.rollback()
        trans.rollback()
    engine.dispose()

def record(i):
    at = datetime(2026, 11, 13, 22, tzinfo=timezone.utc)
    return dict(instrument_id=str(i), session_date="2026-11-13",
                provider="fixture", currency="EUR", open="10", high="12",
                low="9", close="11", volume=100, published_at=at.isoformat(),
                first_available_at=at.isoformat())

def test_import_idempotence_and_revision(db):
    i = uuid4()
    db.add(Instrument(id=i, name="Integration fixture", asset_type="equity", status="active"))
    db.flush()
    row = record(i)
    assert import_bar(db, row) == "created"
    assert import_bar(db, row) == "unchanged"
    row["close"] = "11.5"
    assert import_bar(db, row) == "revised"
    bars = db.scalars(select(Bar).where(Bar.instrument_id == i).order_by(Bar.revision)).all()
    assert [x.revision for x in bars] == [1, 2]
    assert str(bars[0].close) != str(bars[1].close)

def test_import_dry_run_does_not_write(db):
    i = uuid4()
    db.add(Instrument(id=i, name="Dry-run fixture", asset_type="equity", status="active"))
    db.flush()
    assert import_bar(db, record(i), dry_run=True) == "created"
    assert db.scalar(select(Bar).where(Bar.instrument_id == i)) is None

def test_yahoo_observations_remain_unverified_in_postgres(db):
    i = uuid4()
    db.add(Instrument(id=i, name="Yahoo staging fixture", asset_type="equity", status="active"))
    db.flush()
    row = record(i)
    row["provider"] = "yahoo"
    assert import_bar(db, row) == "created"
    saved = db.scalar(select(Bar).where(Bar.instrument_id == i))
    assert saved.quality_status == "staged_unverified"
    assert saved.published_at is not None
    assert saved.first_available_at is not None
    assert import_bar(db, row) == "unchanged"
    assert db.query(Bar).filter(Bar.instrument_id == i).count() == 1


def test_yahoo_revision_does_not_promote_legacy_history(db):
    i = uuid4()
    db.add(Instrument(id=i, name="Legacy staging fixture", asset_type="equity", status="active"))
    db.flush()
    row = record(i)
    row["provider"] = "yahoo"
    db.add(Bar(instrument_id=i, session_date=datetime(2026, 11, 13).date(),
               provider="yahoo", revision=1, currency="EUR",
               open=10, high=12, low=9, close=11, volume=100,
               published_at=None, first_available_at=None,
               ingested_at=datetime.now(timezone.utc), quality_status="legacy_unverified"))
    db.flush()
    row["close"] = "11.5"
    assert import_bar(db, row) == "revised"
    saved = db.scalars(select(Bar).where(Bar.instrument_id == i).order_by(Bar.revision)).all()
    assert [(x.revision, x.quality_status) for x in saved] == [
        (1, "legacy_unverified"), (2, "staged_unverified")]
    assert saved[0].published_at is None
    assert saved[0].first_available_at is None


def test_shared_temporal_reference_persists_valid_and_rejects_future_without_write(db):
    i = uuid4()
    db.add(Instrument(id=i, name="Temporal validation fixture", asset_type="equity", status="active"))
    db.flush()
    reference = datetime(2026, 11, 14, 12, tzinfo=timezone.utc)
    valid = record(i)
    valid["provider"] = "yahoo"
    assert import_bar(db, valid, validation_time=reference) == "created"
    saved = db.scalars(select(Bar).where(Bar.instrument_id == i)).all()
    assert len(saved) == 1
    assert saved[0].quality_status == "staged_unverified"

    future = record(i)
    future["session_date"] = "2026-11-14"
    future_at = datetime(2026, 11, 15, 12, tzinfo=timezone.utc).isoformat()
    future.update(provider="yahoo", published_at=future_at, first_available_at=future_at)
    with pytest.raises(InvalidMarketData, match="future publication"):
        import_bar(db, future, validation_time=reference)
    assert db.query(Bar).filter(Bar.instrument_id == i).count() == 1


def test_yahoo_subscale_float_reimport_is_unchanged_at_numeric_storage_scale(db):
    i = uuid4()
    db.add(Instrument(id=i, name="Numeric scale fixture", asset_type="equity", status="active"))
    db.flush()
    row = record(i)
    row.update(provider="yahoo", open="122.19000244140625", high="122.69999694824219",
               low="121.31999969482422", close="121.37000274658203")
    assert import_bar(db, row) == "created"
    assert import_bar(db, row) == "unchanged"
    saved = db.scalars(select(Bar).where(Bar.instrument_id == i)).all()
    assert len(saved) == 1
    assert str(saved[0].open) == "122.19000244"


def test_partial_checkpoint(db, monkeypatch):
    from app import collector
    from types import SimpleNamespace
    from datetime import date
    import pandas as pd
    import yfinance
    i = uuid4()
    db.add(Instrument(id=i, name="Partial fixture", asset_type="equity", status="active"))
    db.flush()
    ident = SimpleNamespace(instrument_id=i, symbol="TEST", currency="USD", mic="XNYS")
    frame = pd.DataFrame([[10,12,9,11,100],[10,12,9,None,100],[10,12,9,11,100]],
                         columns=["Open","High","Low","Close","Volume"],
                         index=pd.to_datetime(["2026-12-01","2026-12-02","2026-12-04"]))
    monkeypatch.setattr(yfinance.Ticker, "history", lambda *a, **k: frame)
    def run(dry=False):
        return collector.collect_checkpoint(db, ident, start=date(2026,12,1),
            end=date(2026,12,7), dry_run=dry, retry_delay=0)
    def bars():
        return db.scalars(select(Bar).where(Bar.instrument_id == i)).all()
    db.commit()
    assert run(True)["error"] and not bars()
    for key in ("created", "unchanged"):
        result = run()
        assert result["error"]
        failure, = result["attempt_errors"]
        assert failure["missing_sessions"] == ["2026-12-02","2026-12-03"]
        assert failure["saved"][key] == 2
        assert len(bars()) == 2
        assert all(b.revision == 1 and b.provider == "yahoo" and b.first_available_at
                   and b.quality_status == "staged_unverified" for b in bars())
    frame.index = pd.to_datetime(["2026-12-01","2026-12-01","2026-12-04"])
    assert "duplicate" in run()["attempt_errors"][0]["message"]
    assert len(bars()) == 2
