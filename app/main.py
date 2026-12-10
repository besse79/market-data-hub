from datetime import date, datetime, timedelta, timezone
from importlib.metadata import PackageNotFoundError, version
from uuid import UUID
from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select, func, and_
from sqlalchemy.orm import Session
from app.db import SessionLocal
from app.models import Bar, FxRate, Identifier, Instrument
from app.market_calendar import calendar_for_mic, UnsupportedMarketCalendar

app = FastAPI(title="MarketDataHub", version="0.1.0")

def session():
    with SessionLocal() as db:
        yield db

def cutoff(as_of: datetime) -> datetime:
    if as_of.tzinfo is None:
        raise HTTPException(422, "as_of must contain timezone")
    if as_of > datetime.now(timezone.utc):
        raise HTTPException(422, "future as_of forbidden")
    return as_of

@app.get("/health/live")
def live():
    return {"status": "ok"}

@app.get("/v1/calendars/sessions")
def calendar_sessions(mic: str, start: date, end_exclusive: date):
    """Return exchange-calendar sessions for a MIC; this is not a quote source."""
    normalized = mic.strip().upper()
    if not normalized or end_exclusive <= start:
        raise HTTPException(422, "invalid market calendar range")
    try:
        calendar = calendar_for_mic(normalized)
        labels = calendar.sessions_in_range(start, end_exclusive - timedelta(days=1))
        package_version = version("exchange-calendars")
    except (UnsupportedMarketCalendar, ValueError, PackageNotFoundError) as exc:
        raise HTTPException(422, "unsupported market calendar") from exc
    if len(labels) > 1000:
        raise HTTPException(422, "calendar result exceeds limit; narrow date range")
    items = []
    for label in labels:
        session_day = label.date()
        opens = calendar.session_open(label).isoformat()
        closes = calendar.session_close(label).isoformat()
        items.append({"date": session_day, "opens_at": opens, "closes_at": closes})
    return {"mic": normalized, "calendar": calendar.name,
            "calendar_source": "exchange_calendars", "calendar_version": package_version,
            "start": start, "end_exclusive": end_exclusive, "items": items}

@app.get("/v1/instruments")
def instruments(symbol: str, mic: str, as_of: datetime, db: Session = Depends(session)):
    at = cutoff(as_of)
    rows = db.execute(select(Instrument, Identifier).join(Identifier).where(
        Identifier.symbol == symbol, Identifier.mic == mic,
        Identifier.valid_from <= at,
        (Identifier.valid_to.is_(None) | (Identifier.valid_to > at))
    ).limit(2)).all()
    if not rows:
        raise HTTPException(404, "instrument not found")
    if len(rows) != 1:
        raise HTTPException(409, "ambiguous instrument")
    inst, ident = rows[0]
    return {"instrument_id": inst.id, "name": inst.name, "symbol": ident.symbol, "mic": ident.mic, "currency": ident.currency}

@app.get("/v1/universe")
def current_equity_universe(as_of: datetime,
                            offset: int = Query(0, ge=0),
                            limit: int = Query(500, ge=1, le=1000),
                            db: Session = Depends(session)):
    """List current active EUR/USD equity/stock identities; metadata only."""
    at = cutoff(as_of)
    statement = (select(Instrument, Identifier)
        .join(Identifier)
        .where(
            Instrument.status == "active",
            Instrument.asset_type.in_(("equity", "stock")),
            Identifier.currency.in_(("EUR", "USD")),
            Identifier.valid_from <= at,
            (Identifier.valid_to.is_(None) | (Identifier.valid_to > at)),
        )
        .order_by(Identifier.mic, Identifier.symbol, Identifier.provider,
                  Instrument.id, Identifier.valid_from)
        .offset(offset)
        .limit(limit + 1))
    rows = db.execute(statement).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "as_of": at,
        "identity_only": True,
        "paper_eligible": False,
        "items": [
            {
                "instrument_id": instrument.id,
                "name": instrument.name,
                "asset_type": instrument.asset_type,
                "status": instrument.status,
                "provider": identifier.provider,
                "symbol": identifier.symbol,
                "mic": identifier.mic,
                "currency": identifier.currency,
                "valid_from": identifier.valid_from,
                "valid_to": identifier.valid_to,
            }
            for instrument, identifier in rows
        ],
        "next_offset": offset + limit if has_more else None,
    }

@app.get("/v1/bars")
def bars(instrument_id: UUID, start: date, end: date, as_of: datetime,
         limit: int = Query(500, ge=1, le=1000), provider: str | None = None, db: Session = Depends(session)):
    at = cutoff(as_of)
    if end < start or end > at.date():
        raise HTTPException(422, "invalid date range")
    if not provider or not provider.strip():
        raise HTTPException(422, "provider required to prevent ambiguous multi-source bars")
    identities = list(db.scalars(select(Identifier).where(
        Identifier.instrument_id == instrument_id, Identifier.provider == provider,
        Identifier.currency.in_(("EUR", "USD")), Identifier.valid_from <= at,
        (Identifier.valid_to.is_(None) | (Identifier.valid_to > at))).limit(2)))
    if not identities:
        raise HTTPException(404, "no active EUR/USD provider identifier")
    if len(identities) != 1:
        raise HTTPException(409, "ambiguous active EUR/USD provider identifier")
    identity = identities[0]
    latest = select(Bar.instrument_id, Bar.session_date, Bar.provider, func.max(Bar.revision).label("revision")).where(
        Bar.published_at <= at, Bar.first_available_at <= at
    ).group_by(Bar.instrument_id, Bar.session_date, Bar.provider).subquery()
    rows = db.scalars(select(Bar).join(latest, and_(
        Bar.instrument_id == latest.c.instrument_id, Bar.session_date == latest.c.session_date,
        Bar.provider == latest.c.provider, Bar.revision == latest.c.revision
    )).where(
        Bar.instrument_id == instrument_id, Bar.provider == provider, Bar.session_date >= start, Bar.session_date <= end,
        Bar.currency == identity.currency,
        Bar.published_at <= at, Bar.first_available_at <= at, Bar.quality_status == "valid"
    ).order_by(Bar.session_date, Bar.provider, Bar.revision.desc()).limit(limit + 1)).all()
    if not rows:
        raise HTTPException(404, "no certified bars at as_of")
    if len(rows) > limit:
        raise HTTPException(422, "result exceeds limit; narrow date range")
    return {"instrument_id": instrument_id, "as_of": at,
            "instrument_identity": {
                "instrument_id": instrument_id, "provider": identity.provider,
                "symbol": identity.symbol, "mic": identity.mic,
                "currency": identity.currency, "valid_from": identity.valid_from,
                "valid_to": identity.valid_to,
            },
            "items": [
        {"date": r.session_date, "open": r.open, "high": r.high, "low": r.low,
         "close": r.close, "volume": r.volume, "currency": r.currency,
         "provider": r.provider, "revision": r.revision, "published_at": r.published_at,
         "first_available_at": r.first_available_at,
         "quality_status": r.quality_status} for r in rows]}

@app.get("/v1/fx")
def fx(base: str, quote: str, date: date, as_of: datetime, db: Session = Depends(session)):
    at = cutoff(as_of)
    if base != "EUR" or quote != "USD" or date > at.date():
        raise HTTPException(422, "unsupported pair or future date")
    latest_fx = select(FxRate.base, FxRate.quote, FxRate.effective_date, FxRate.provider,
                       func.max(FxRate.revision).label("revision")).where(
        FxRate.published_at <= at, FxRate.first_available_at <= at
    ).group_by(FxRate.base, FxRate.quote, FxRate.effective_date, FxRate.provider).subquery()
    rows = db.scalars(select(FxRate).join(latest_fx, and_(
        FxRate.base == latest_fx.c.base, FxRate.quote == latest_fx.c.quote,
        FxRate.effective_date == latest_fx.c.effective_date,
        FxRate.provider == latest_fx.c.provider, FxRate.revision == latest_fx.c.revision
    )).where(
        FxRate.base == base, FxRate.quote == quote, FxRate.effective_date == date,
        FxRate.published_at <= at, FxRate.first_available_at <= at,
        FxRate.quality_status == "valid"
    ).order_by(FxRate.revision.desc()).limit(2)).all()
    if not rows:
        raise HTTPException(404, "no certified FX at as_of")
    if len(rows) > 1:
        raise HTTPException(409, "ambiguous FX provider")
    r = rows[0]
    return {"base": base, "quote": quote, "effective_date": date, "rate": r.rate,
            "provider": r.provider, "revision": r.revision,
            "published_at": r.published_at, "first_available_at": r.first_available_at}

@app.get("/v1/legacy/bars")
def legacy_bars(instrument_id: UUID, start: date, end: date,
                limit: int = Query(500, ge=1, le=1000),
                db: Session = Depends(session)):
    """Explicitly non-PIT research data. Never use for as-of backtests."""
    if end < start:
        raise HTTPException(422, "invalid date range")
    rows = db.scalars(select(Bar).where(
        Bar.instrument_id == instrument_id,
        Bar.session_date >= start,
        Bar.session_date <= end,
        Bar.provider == "yahoo",
        Bar.quality_status == "legacy_unverified",
        Bar.published_at.is_(None),
        Bar.first_available_at.is_(None),
    ).order_by(Bar.session_date, Bar.revision.desc()).limit(limit + 1)).all()
    if len(rows) > limit:
        raise HTTPException(422, "result exceeds limit; narrow date range")
    return {"instrument_id": instrument_id, "point_in_time_verified": False,
            "backtest_eligible": False, "items": [
                {"date": r.session_date, "open": r.open, "high": r.high,
                 "low": r.low, "close": r.close, "volume": r.volume,
                 "currency": r.currency, "provider": r.provider,
                 "quality_status": r.quality_status}
                for r in rows]}

@app.get("/v1/legacy/resolve")
def legacy_resolve(symbol: str, db: Session = Depends(session)):
    """Resolve Yahoo source symbols without claiming a verified exchange MIC."""
    from sqlalchemy import text
    row = db.execute(text("""SELECT symbol, name, currency, instrument_id,
        mic, mic_verified FROM legacy_symbol_map WHERE symbol = :symbol"""),
        {"symbol": symbol.strip().upper()}).mappings().first()
    if row is None:
        raise HTTPException(404, "legacy symbol not found")
    return dict(row)

@app.get("/v1/observations/bars")
def observed_bars(instrument_id: UUID, start: date, end: date, as_of: datetime,
                  limit: int = Query(500, ge=1, le=1000), db: Session = Depends(session)):
    """Observed Yahoo data with factual provenance, not certified historical PIT."""
    at = cutoff(as_of)
    if end < start or end >= at.date():
        raise HTTPException(422, "only completed prior UTC dates allowed")
    active = list(db.scalars(select(Identifier).where(
        Identifier.instrument_id == instrument_id, Identifier.provider == "yahoo",
        Identifier.currency.in_(("EUR", "USD")), Identifier.valid_from <= at,
        (Identifier.valid_to.is_(None) | (Identifier.valid_to > at))).limit(2)))
    if not active:
        raise HTTPException(404, "no active EUR/USD Yahoo identifier")
    if len(active) != 1:
        raise HTTPException(409, "ambiguous active EUR/USD Yahoo identifier")
    identity = active[0]
    latest = select(Bar.session_date, Bar.provider,
                    func.max(Bar.revision).label("revision")).where(
        Bar.instrument_id == instrument_id, Bar.provider == "yahoo",
        Bar.session_date.between(start, end), Bar.ingested_at <= at,
        Bar.published_at <= at, Bar.first_available_at <= at
    ).group_by(Bar.session_date, Bar.provider).subquery()
    rows = db.scalars(select(Bar).join(latest, and_(
        Bar.session_date == latest.c.session_date,
        Bar.revision == latest.c.revision,
        Bar.provider == latest.c.provider,
    )).where(Bar.instrument_id == instrument_id, Bar.provider == "yahoo",
        Bar.quality_status == "staged_unverified", Bar.currency.in_(("EUR", "USD")),
        Bar.first_available_at <= at, Bar.published_at <= Bar.first_available_at,
        Bar.session_date < func.date(Bar.first_available_at),
        Bar.open > 0, Bar.close > 0, Bar.low > 0, Bar.volume >= 0,
        Bar.high >= func.greatest(Bar.open, Bar.close, Bar.low),
        Bar.low <= func.least(Bar.open, Bar.close, Bar.high)
    ).order_by(Bar.session_date).limit(limit + 1)).all()
    if len(rows) > limit:
        raise HTTPException(422, "result exceeds limit")
    return {"instrument_id": instrument_id, "as_of": at,
            "instrument_identity": {
                "instrument_id": instrument_id, "provider": identity.provider,
                "symbol": identity.symbol, "mic": identity.mic,
                "currency": identity.currency, "valid_from": identity.valid_from,
                "valid_to": identity.valid_to,
            },
            "point_in_time_verified": False, "paper_eligible": False,
            "items": [{"date": r.session_date, "open": r.open, "high": r.high,
                       "low": r.low, "close": r.close, "volume": r.volume,
                       "currency": r.currency, "provider": r.provider,
                       "revision": r.revision, "published_at": r.published_at,
                       "first_available_at": r.first_available_at,
                       "ingested_at": r.ingested_at,
                       "observed_at": r.first_available_at,
                       "quality_status": r.quality_status} for r in rows]}
