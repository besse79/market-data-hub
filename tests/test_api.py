from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from app.main import app, bars, calendar_sessions, current_equity_universe, observed_bars, session

client = TestClient(app)

def test_liveness():
    assert client.get("/health/live").json() == {"status": "ok"}

def test_current_equity_universe_is_paginated_and_identity_only():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    instrument_id = UUID("00000000-0000-4000-8000-000000000900")
    instrument = SimpleNamespace(id=instrument_id, name="Fixture Corp",
                                 asset_type="equity", status="active")
    identifier = SimpleNamespace(instrument_id=instrument_id, provider="yahoo",
                                 symbol="FIX", mic="XNAS", currency="USD",
                                 valid_from=now-timedelta(days=30), valid_to=None)
    second_instrument = SimpleNamespace(
        id=UUID("00000000-0000-4000-8000-000000000901"), name="Second Corp",
        asset_type="stock", status="active")
    second_identifier = SimpleNamespace(
        instrument_id=second_instrument.id, provider="yahoo", symbol="FIX2",
        mic="XNAS", currency="USD", valid_from=now-timedelta(days=30), valid_to=None)

    class FakeRows(list):
        def all(self):
            return self

    class FakeDB:
        statement = None
        rows = [(instrument, identifier),
                (second_instrument, second_identifier)]
        def execute(self, statement):
            self.statement = statement
            return FakeRows(self.rows)

    db = FakeDB()
    body = jsonable_encoder(current_equity_universe(now, offset=0, limit=1, db=db))
    assert body["identity_only"] is True
    assert body["paper_eligible"] is False
    assert body["next_offset"] == 1
    assert body["items"] == [{
        "instrument_id": str(instrument_id), "name": "Fixture Corp",
        "asset_type": "equity", "status": "active", "provider": "yahoo",
        "symbol": "FIX", "mic": "XNAS", "currency": "USD",
        "valid_from": identifier.valid_from.isoformat(), "valid_to": None,
    }]
    db.rows = [(second_instrument, second_identifier)]
    stock_body = jsonable_encoder(current_equity_universe(now, offset=0, limit=1, db=db))
    assert stock_body["items"][0]["asset_type"] == "stock"
    assert stock_body["items"][0]["symbol"] == "FIX2"
    sql = str(db.statement.compile(compile_kwargs={"literal_binds": True}))
    assert "instruments.status = 'active'" in sql
    assert "instruments.asset_type IN ('equity', 'stock')" in sql
    assert "instrument_identifiers.currency IN ('EUR', 'USD')" in sql
    assert "LIMIT 2" in sql

def test_current_equity_universe_future_cutoff_does_not_query_database():
    future = datetime.now(timezone.utc) + timedelta(days=1)
    class FakeDB:
        calls = 0
        def execute(self, _statement):
            self.calls += 1
            raise AssertionError("future cutoff must fail before database query")
    db = FakeDB()
    try:
        current_equity_universe(future, db=db)
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("future universe cutoff must be rejected")
    assert db.calls == 0

def test_future_cutoff_rejected_without_db():
    future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    response = client.get("/v1/fx", params={"base":"EUR","quote":"USD","date":"2026-01-02","as_of":future})
    assert response.status_code == 422

def test_unsupported_fx_pair_rejected_without_db():
    response = client.get("/v1/fx", params={"base":"GBP","quote":"USD","date":"2025-01-02","as_of":"2026-01-02T00:00:00Z"})
    assert response.status_code == 422

def test_observations_reject_same_day_and_future_cutoff():
    now = datetime.now(timezone.utc)
    params = {"instrument_id": "00000000-0000-0000-0000-000000000001",
              "start": now.date().isoformat(), "end": now.date().isoformat(),
              "as_of": now.isoformat()}
    assert client.get("/v1/observations/bars", params=params).status_code == 422
    params["as_of"] = (now + timedelta(days=2)).isoformat()
    assert client.get("/v1/observations/bars", params=params).status_code == 422

def test_exchange_calendar_endpoint_returns_sessions_and_rejects_unknown_mic():
    body = calendar_sessions("XNYS", date(2026, 11, 26), date(2026, 11, 30))
    assert body["mic"] == "XNYS"
    assert body["calendar_source"] == "exchange_calendars"
    assert body["calendar_version"]
    assert [row["date"] for row in body["items"]] == [date(2026, 11, 27)]
    assert body["items"][0]["opens_at"].endswith("+00:00")
    assert body["items"][0]["closes_at"].endswith("+00:00")
    try:
        calendar_sessions("ZZZZ", date(2026, 11, 26), date(2026, 11, 30))
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("unknown MIC must fail closed")

def test_observed_bars_return_exact_staged_provenance_and_identity():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    instrument_id = UUID("00000000-0000-4000-8000-000000000806")
    session_day = now.date() - timedelta(days=2)
    published = datetime.combine(session_day + timedelta(days=1), datetime.min.time(), timezone.utc)
    available = published + timedelta(minutes=5)
    identity = SimpleNamespace(
        instrument_id=instrument_id, provider="yahoo", symbol="FIXTURE",
        mic="XNAS", currency="USD", valid_from=now - timedelta(days=30), valid_to=None)
    bar = SimpleNamespace(
        instrument_id=instrument_id, session_date=session_day,
        open=10, high=11, low=9, close=10.5, volume=1234,
        currency="USD", provider="yahoo", revision=7,
        published_at=published, first_available_at=available,
        ingested_at=available + timedelta(seconds=1), quality_status="staged_unverified")

    class ScalarRows(list):
        def all(self):
            return self

    class FakeDB:
        calls = 0
        def scalars(self, _statement):
            self.calls += 1
            return ScalarRows([identity] if self.calls == 1 else [bar])

    db = FakeDB()
    body = jsonable_encoder(observed_bars(
        instrument_id, session_day, session_day, now, limit=500, db=db))
    assert body["paper_eligible"] is False
    assert body["point_in_time_verified"] is False
    assert body["instrument_identity"] == {
        "instrument_id": str(instrument_id), "provider": "yahoo", "symbol": "FIXTURE",
        "mic": "XNAS", "currency": "USD",
        "valid_from": identity.valid_from.isoformat(), "valid_to": None}
    item = body["items"][0]
    assert item["provider"] == "yahoo"
    assert item["revision"] == 7
    assert item["published_at"] == published.isoformat()
    assert item["first_available_at"] == available.isoformat()
    assert item["observed_at"] == item["first_available_at"]
    assert item["ingested_at"] == bar.ingested_at.isoformat()
    assert item["quality_status"] == "staged_unverified"

def test_observed_bars_reject_ambiguous_active_identity():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    instrument_id = UUID("00000000-0000-4000-8000-000000000807")
    identity = SimpleNamespace(
        instrument_id=instrument_id, provider="yahoo", symbol="FIXTURE",
        mic="XNAS", currency="USD", valid_from=now - timedelta(days=30), valid_to=None)

    class FakeDB:
        def scalars(self, _statement):
            return [identity, identity]

    try:
        observed_bars(instrument_id, now.date()-timedelta(days=2),
                      now.date()-timedelta(days=2), now, limit=500, db=FakeDB())
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("ambiguous active identity must fail closed")

def test_qualified_bars_return_the_same_point_in_time_identity():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    instrument_id = UUID("00000000-0000-4000-8000-000000000808")
    session_day = now.date() - timedelta(days=2)
    published = now - timedelta(minutes=5)
    available = published + timedelta(minutes=1)
    identity = SimpleNamespace(
        instrument_id=instrument_id, provider="yahoo", symbol="FIXTURE",
        mic="XNAS", currency="USD", valid_from=now-timedelta(days=30), valid_to=None)
    bar = SimpleNamespace(
        instrument_id=instrument_id, session_date=session_day,
        open=10, high=11, low=9, close=10.5, volume=1234,
        currency="USD", provider="yahoo", revision=9,
        published_at=published, first_available_at=available, quality_status="valid")

    class ScalarRows(list):
        def all(self):
            return self

    class FakeDB:
        calls = 0
        def scalars(self, _statement):
            self.calls += 1
            return ScalarRows([identity] if self.calls == 1 else [bar])

    body = jsonable_encoder(bars(instrument_id, session_day, session_day, now,
                                 provider="yahoo", limit=500, db=FakeDB()))
    assert body["as_of"] == now.isoformat()
    assert body["instrument_identity"] == {
        "instrument_id": str(instrument_id), "provider": "yahoo", "symbol": "FIXTURE",
        "mic": "XNAS", "currency": "USD",
        "valid_from": identity.valid_from.isoformat(), "valid_to": None}
    assert body["items"][0]["quality_status"] == "valid"
