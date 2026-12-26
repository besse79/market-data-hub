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
from app.ingestion import IngestionClockRewind, import_bar
from app.market_calendar import expected_sessions
from app.providers.yahoo import yahoo_daily_record

LOG = logging.getLogger(__name__)

class IncompleteYahooCandle(ValueError):
    def __init__(self, symbol: str, session_date: date):
        self.session_date = session_date
        super().__init__(f"Yahoo incomplete OHLCV {symbol} {session_date}")


class IncompleteYahooHistory(ValueError):
    def __init__(self, symbol: str, mic: str, expected, received):
        self.expected_sessions = tuple(expected)
        self.received_sessions = tuple(sorted(received))
        self.missing_sessions = tuple(sorted(set(self.expected_sessions) - set(self.received_sessions)))
        super().__init__(
            f"Yahoo incomplete history {symbol} {mic}: "
            f"expected={len(self.expected_sessions)} received={len(self.received_sessions)} "
            f"missing={[d.isoformat() for d in self.missing_sessions]} "
            f"received_sessions={[d.isoformat() for d in self.received_sessions]}"
        )


def retryable_error(exc, end, *, mic=None, start=None):
    # Roll back the entire instrument and fetch once more with a fresh UTC reading.
    if isinstance(exc, IngestionClockRewind):
        return True
    if isinstance(exc, (IncompleteYahooCandle, IncompleteYahooHistory)):
        if mic is None or start is None:
            return False
        try:
            sessions = expected_sessions(mic, start, end)
        except ValueError:
            return False
        if not sessions:
            return False
        latest_expected = sessions[-1]
        if isinstance(exc, IncompleteYahooCandle):
            return exc.session_date == latest_expected
        return latest_expected in exc.missing_sessions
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


def fetch_yahoo(symbol: str, start: date, end: date, *, partial=False):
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
            if partial:
                result.append((idx.date(), None))
                continue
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


def collect_one(db: Session, *, instrument_id, symbol: str, mic: str, currency: str,
                start: date, end: date, dry_run=False, fetch=fetch_yahoo, partial=False):
    if currency not in ("EUR", "USD"):
        raise ValueError("Trading Factory requires EUR/USD")
    if end <= start:
        raise ValueError("end must be after start")
    range_reference = datetime.now(timezone.utc)
    if end > range_reference.date() + timedelta(days=1):
        raise ValueError("future collection range")
    expected = expected_sessions(mic, start, end)
    stats = {"created": 0, "revised": 0, "unchanged": 0}
    if not expected:
        LOG.info("no exchange sessions in collection range symbol=%s mic=%s start=%s end=%s",
                 symbol, mic, start, end)
        return stats
    operation_started_ns = time.monotonic_ns()
    if partial and fetch is fetch_yahoo:
        from functools import partial as bind
        fetch = bind(fetch, partial=True)
    rows = list(fetch(symbol, start, end))
    observed_at = datetime.now(timezone.utc)
    seen_dates = set()
    for session_date, row in rows:
        if session_date in seen_dates:
            raise ValueError(f"duplicate Yahoo candle for {symbol} on {session_date}")
        seen_dates.add(session_date)
        if not start <= session_date < end:
            raise ValueError("provider returned out-of-range candle")
    non_sessions = sorted(seen_dates - set(expected))
    if non_sessions:
        raise ValueError(
            f"Yahoo returned non-session dates for {symbol} {mic}: "
            f"{[d.isoformat() for d in non_sessions]}"
        )
    rows = [(day, row) for day, row in rows if row is not None]
    received = {day for day, _ in rows}
    if set(expected) - received:
        gap = IncompleteYahooHistory(symbol, mic, expected, received)
        if not partial or not rows:
            raise gap
        stats["gap"] = gap
    for session_date, row in rows:
        provider_timestamp = getattr(getattr(row, "name", None), "isoformat", None)
        provider_timestamp = provider_timestamp() if provider_timestamp else session_date.isoformat()
        bar = yahoo_daily_record(
            instrument_id=str(instrument_id), session_date=session_date,
            currency=currency, open=row["Open"], high=row["High"],
            low=row["Low"], close=row["Close"], volume=yahoo_volume(row["Volume"]),
            observed_at=observed_at, validation_time=observed_at,
            symbol=symbol, mic=mic, provider_timestamp=provider_timestamp,
            operation_started_ns=operation_started_ns,
        )
        raw = dict(instrument_id=str(bar.instrument_id), session_date=bar.session_date.isoformat(),
                   provider=bar.provider, currency=bar.currency, open=str(bar.open),
                   high=str(bar.high), low=str(bar.low), close=str(bar.close),
                   volume=bar.volume, published_at=bar.published_at.isoformat(),
                   first_available_at=bar.first_available_at.isoformat())
        stats[import_bar(db, raw, dry_run=dry_run, validation_time=observed_at)] += 1
    return stats

def collect_checkpoint(db, ident, *, start, end, dry_run, retry_delay, attempts=2):
    identity = {"instrument_id": str(ident.instrument_id), "symbol": ident.symbol,
                "currency": ident.currency, "mic": ident.mic}
    mic = ident.mic
    failures = []
    for attempt in range(1, attempts + 1):
        try:
            stats = collect_one(db, **identity, start=start, end=end, dry_run=dry_run, partial=True)
            gap = stats.pop("gap", None)
            if dry_run:
                db.rollback()
            else:
                db.commit()
            if gap:
                gap.saved = stats if not dry_run else {}
                raise gap
            LOG.info("collected %s %s attempt=%s %s", identity["symbol"], mic, attempt, stats)
            if failures:
                stats["attempt_errors"] = failures
            return stats
        except Exception as exc:
            if not hasattr(exc, "saved"):
                db.rollback()
            temporary = retryable_error(exc, end, mic=mic, start=start)
            retry = temporary and attempt < attempts
            failure = {**identity, "mic": mic, "attempt": attempt, "temporary": temporary,
                       "type": type(exc).__name__, "message": str(exc)[:500]}
            if isinstance(exc, IncompleteYahooHistory):
                failure["missing_sessions"] = [d.isoformat() for d in exc.missing_sessions]
                failure["saved"] = getattr(exc, "saved", {})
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
