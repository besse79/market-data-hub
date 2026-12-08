"""PostgreSQL-only observation contract test; writes roll back before return."""
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.main import bars, observed_bars
from app.models import Bar, Identifier, Instrument


@pytest.mark.skipif(not os.getenv("MKD_TEST_DATABASE_URL"),
                    reason="requires an explicitly configured isolated MKD test database")
def test_observation_contract_selects_yahoo_revision_and_preserves_provenance():
    engine = create_engine(os.environ["MKD_TEST_DATABASE_URL"])
    try:
        with engine.connect() as connection:
            if connection.execute(text("SELECT current_database()")).scalar_one() != "mkd":
                pytest.skip("MKD_TEST_DATABASE_URL must name the disposable CI database `mkd`")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        available = now - timedelta(minutes=2)
        published = available - timedelta(minutes=1)
        day = available.date() - timedelta(days=1)
        instrument_id = uuid4()
        with Session(engine) as db:
            try:
                db.add(Instrument(id=instrument_id, name="Provenance test only",
                                  asset_type="equity", status="active"))
                db.flush()
                identity = Identifier(instrument_id=instrument_id, provider="yahoo",
                                      symbol="MKDTEST", mic="XNAS", currency="USD",
                                      valid_from=now-timedelta(days=30), valid_to=None)
                db.add(identity)
                db.flush()
                for provider, revision, close in (("yahoo", 1, 10),
                                                  ("yahoo", 2, 10.5),
                                                  ("fixture-provider", 99, 99)):
                    db.add(Bar(instrument_id=instrument_id, session_date=day,
                               provider=provider, revision=revision, currency="USD",
                               open=10, high=close, low=9, close=close, volume=100,
                               published_at=published, first_available_at=available,
                               ingested_at=available, quality_status="staged_unverified"))
                db.flush()
                result = observed_bars(instrument_id, day, day, now, limit=500, db=db)
                assert result["paper_eligible"] is False
                assert result["point_in_time_verified"] is False
                assert result["instrument_identity"]["symbol"] == "MKDTEST"
                assert result["instrument_identity"]["mic"] == "XNAS"
                assert len(result["items"]) == 1
                row = result["items"][0]
                assert row["provider"] == "yahoo"
                assert row["revision"] == 2
                assert row["published_at"] == published
                assert row["first_available_at"] == available
                assert row["observed_at"] == available
                assert row["quality_status"] == "staged_unverified"

                db.add(Bar(instrument_id=instrument_id, session_date=day,
                           provider="yahoo", revision=3, currency="USD",
                           open=10, high=11, low=9, close=10.75, volume=200,
                           published_at=published, first_available_at=available,
                           ingested_at=available, quality_status="valid"))
                db.flush()
                certified = bars(instrument_id, day, day, now,
                                 provider="yahoo", limit=500, db=db)
                assert certified["instrument_identity"]["symbol"] == "MKDTEST"
                assert certified["instrument_identity"]["valid_to"] is None
                assert len(certified["items"]) == 1
                assert certified["items"][0]["revision"] == 3
                assert certified["items"][0]["quality_status"] == "valid"
            finally:
                db.rollback()
    finally:
        engine.dispose()
