"""Yahoo EOD ingestion into MKD only. No W database access.

Progress is durable per instrument via committed EOD rows; reruns are idempotent.
"""
import argparse
import logging
import time
from datetime import date, datetime, timedelta, timezone
from numbers import Real
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

from curl_cffi.requests.exceptions import RequestException
from yfinance.exceptions import YFRateLimitError
from app.validation import decimal, InvalidMarketData
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.db import SessionLocal
from app.models import Identifier
from app.ingestion import import_bar
from app.providers.yahoo import yahoo_daily_record

LOG = logging.getLogger(__name__)

class IncompleteYahooCandle(ValueError):
    def __init__(self, symbol: str, session_date: date):
        self.session_date = session_date
        super().__init__(f"Yahoo incomplete OHLCV {symbol} {session_date}")


def retryable_error(exc, end):
    if isinstance(exc, IncompleteYahooCandle):
        return exc.session_date == end - timedelta(days=1)
    if isinstance(exc, YFRateLimitError):
        return True
    if isinstance(exc, HTTPError):
        return exc.code in (408, 429, 500, 502, 503, 504)
    if isinstance(exc, RequestException):
        status = getattr(exc.response, "status_code", None)
        return status in (408, 429, 500, 502, 503, 504) or exc.code in (6, 7, 18, 28, 52, 55, 56)
    if isinstance(exc, URLError):
        exc = exc.reason
    return isinstance(exc, (TimeoutError, ConnectionError))


def fetch_yahoo(symbol: str, start: date, end: date):
    """Fetch unadjusted daily OHLCV. end is exclusive; caller checks freshness."""
    import yfinance as yf
    frame = yf.Ticker(symbol).history(
        start=start.isoformat(), end=end.isoformat(),
        interval="1d", auto_adjust=False, actions=False,
        raise_errors=True,
    )
    if frame is None or frame.empty:
        return []
    required = {"Open", "High", "Low", "Close", "Volume"}
    if not required.issubset(frame.columns):
        raise ValueError("Yahoo missing OHLCV columns")
    result = []
    for idx, row in frame.iterrows():
        if row[list(required)].isna().any():
            raise IncompleteYahooCandle(symbol, idx.date())
        result.append((idx.date(), row))
    return result

def yahoo_volume(value):
    # pandas iterrows promotes integer volume to floating point with OHLC.
    if isinstance(value, bool) or not isinstance(value, Real):
        raise InvalidMarketData("invalid Yahoo volume")
    n = decimal(value, "volume")
    if n < 0 or n != n.to_integral_value() or n > 2**63 - 1:
        raise InvalidMarketData("invalid Yahoo volume")
    return int(n)


def collect_one(db: Session, *, instrument_id, symbol: str, currency: str,
                start: date, end: date, dry_run=False, fetch=fetch_yahoo):
    if currency not in ("EUR", "USD"):
        raise ValueError("Trading Factory requires EUR/USD")
    if end <= start:
        raise ValueError("end must be after start")
    if end > datetime.now(timezone.utc).date() + timedelta(days=1):
        raise ValueError("future collection range")
    rows = list(fetch(symbol, start, end))
    if not rows:
        raise ValueError(f"Yahoo returned no candles for {symbol} in requested range")
    observed_at = datetime.now(timezone.utc)
    stats = {"created": 0, "revised": 0, "unchanged": 0}
    seen_dates = set()
    for session_date, row in rows:
        if session_date in seen_dates:
            raise ValueError(f"duplicate Yahoo candle for {symbol} on {session_date}")
        seen_dates.add(session_date)
        if not start <= session_date < end:
            raise ValueError("provider returned out-of-range candle")
        bar = yahoo_daily_record(
            instrument_id=str(instrument_id), session_date=session_date,
            currency=currency, open=row["Open"], high=row["High"],
            low=row["Low"], close=row["Close"], volume=yahoo_volume(row["Volume"]),
            observed_at=observed_at,
        )
        raw = dict(instrument_id=str(bar.instrument_id), session_date=bar.session_date.isoformat(),
                   provider=bar.provider, currency=bar.currency, open=str(bar.open),
                   high=str(bar.high), low=str(bar.low), close=str(bar.close),
                   volume=bar.volume, published_at=bar.published_at.isoformat(),
                   first_available_at=bar.first_available_at.isoformat())
        stats[import_bar(db, raw, dry_run=dry_run)] += 1
    return stats

def collect_checkpoint(db, ident, *, start, end, dry_run, retry_delay):
    identity = {"instrument_id": str(ident.instrument_id), "symbol": ident.symbol,
                "currency": ident.currency}
    mic = ident.mic
    failures = []
    for attempt in (1, 2):
        try:
            stats = collect_one(db, **identity, start=start, end=end, dry_run=dry_run)
            if dry_run:
                db.rollback()
            else:
                db.commit()
            LOG.info("collected %s %s attempt=%s %s", identity["symbol"], mic, attempt, stats)
            if failures:
                stats["attempt_errors"] = failures
            return stats
        except Exception as exc:
            db.rollback()
            temporary = retryable_error(exc, end)
            retry = temporary and attempt == 1
            failure = {**identity, "mic": mic, "attempt": attempt, "temporary": temporary,
                       "type": type(exc).__name__, "message": str(exc)[:500]}
            failures.append(failure)
            LOG.exception("EOD failure %s range=[%s,%s) retry=%s", failure, start, end, retry)
            if not retry:
                return {"error": True, "attempt_errors": failures}
            time.sleep(retry_delay)


def run(*, start: date, end: date, limit: int, dry_run: bool, delay: float, offset: int = 0):
    if limit < 1 or delay < 0 or offset < 0:
        raise ValueError("invalid limit/delay")
    results = []
    with SessionLocal() as db:
        # Only active, currently valid Yahoo identifiers.
        at = datetime.now(timezone.utc)
        ids = db.execute(select(Identifier).where(
            Identifier.provider == "yahoo", Identifier.currency.in_(("EUR", "USD")), Identifier.valid_from <= at,
            (Identifier.valid_to.is_(None) | (Identifier.valid_to > at))
        ).order_by(Identifier.symbol, Identifier.mic, Identifier.id).offset(offset).limit(limit)).scalars().all()
        instruments = [
            SimpleNamespace(symbol=ident.symbol, currency=ident.currency, mic=ident.mic,
                            instrument_id=ident.instrument_id)
            for ident in ids
        ]
        for ident in instruments:
            stats = collect_checkpoint(
                db, ident, start=start, end=end, dry_run=dry_run, retry_delay=max(3, delay)
            )
            results.append((ident.symbol, stats))
            if delay:
                time.sleep(delay)
    return results

def main():
    parser = argparse.ArgumentParser(description="MKD EOD Yahoo ingestion")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True,
                        help="Exclusive UTC session date")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--offset", type=int, default=0, help="Skip earlier identifiers for deterministic batches")
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    result = run(start=args.start, end=args.end, limit=args.limit,
                 delay=args.delay, dry_run=args.dry_run, offset=args.offset)
    if any("error" in stats for _, stats in result):
        raise SystemExit(1)

if __name__ == "__main__":
    main()
