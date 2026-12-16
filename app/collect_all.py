"""Fail-closed EOD batch orchestration for the complete MKD Yahoo universe.

Only invokes MKD collector. No connection to W is made.
"""
import argparse
import json
import logging
import time
from datetime import date, datetime, timezone
from pathlib import Path
from sqlalchemy import select, func
from app.db import SessionLocal
from app.models import Identifier
from app.collector import run, collect_checkpoint

def recover_one(failure, *, start, end, delay):
    """Retry a rolled-back checkpoint only while its full identity is unchanged."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        matches = db.scalars(select(Identifier).where(
            Identifier.provider == "yahoo", Identifier.symbol == failure["symbol"],
            Identifier.mic == failure["mic"], Identifier.currency == failure["currency"],
            Identifier.valid_from <= now,
            Identifier.valid_to.is_(None) | (Identifier.valid_to > now)
        ).with_for_update()).all()
        if len(matches) != 1 or str(matches[0].instrument_id) != failure["instrument_id"]:
            return {"error": True, "reason": "identity_changed"}
        return collect_checkpoint(db, matches[0], start=start, end=end,
                                  dry_run=False, retry_delay=delay, attempts=1)


def recover_partial(results, *, start, end, delay, recover):
    """One bounded final pass, never replay the universe or a successful checkpoint."""
    failed = [(i, s) for i, (_, s) in enumerate(results) if "error" in s]
    if len(failed) > 8:
        return []  # Avoid amplifying a broad provider or database outage.
    trace = []
    for index, stats in failed:
        errors = stats.get("attempt_errors", [])
        symbol = results[index][0]
        if (len(errors) != 2 or not all(e.get("temporary") is True for e in errors)
                or any(e.get("symbol") != symbol for e in errors)
                or any(errors[0].get(k) != errors[1].get(k)
                       for k in ("instrument_id", "mic", "currency"))):
            continue
        time.sleep(max(3, delay))
        result = recover(errors[-1], start=start, end=end, delay=delay)
        extra = [dict(e, attempt=3) for e in result.get("attempt_errors", [])]
        results[index] = symbol, dict(result, attempt_errors=errors + extra)
        trace.append({"symbol": symbol, "instrument_id": errors[-1]["instrument_id"],
                      "checked_at": datetime.now(timezone.utc).isoformat(),
                      "success": "error" not in result, "reason": result.get("reason"),
                      "counts": {k: result[k] for k in ("created", "unchanged", "revised") if k in result}})
    return trace


def collect_all(*, start: date, end: date, batch_size: int = 100,
                delay: float = 1.0, dry_run: bool = False, collect=run,
                count=None, recover=recover_one):
    if batch_size < 1 or delay < 0 or end <= start:
        raise ValueError("invalid collection parameters")
    if count is None:
        with SessionLocal() as db:
            now = datetime.now(timezone.utc)
            count = db.scalar(select(func.count()).select_from(Identifier).where(
                Identifier.provider == "yahoo", Identifier.currency.in_(("EUR", "USD")), Identifier.valid_from <= now,
                (Identifier.valid_to.is_(None) | (Identifier.valid_to > now))
            ))
    if not isinstance(count, int) or count < 1:
        raise ValueError("no Yahoo identifiers available")
    results = []
    for offset in range(0, count, batch_size):
        expected = min(batch_size, count - offset)
        batch = collect(start=start, end=end, limit=expected,
                        offset=offset, delay=delay, dry_run=dry_run)
        if len(batch) != expected:
            raise RuntimeError(f"universe changed during collection at offset {offset}: expected {expected}, got {len(batch)}")
        results.extend(batch)
    trace = [] if dry_run else recover_partial(results, start=start, end=end, delay=delay, recover=recover)
    failed = [symbol for symbol, stats in results if "error" in stats]
    # Downstream consumers require zero unresolved errors. Preserve every failed
    # attempt and the matching committed checkpoint separately for audit.
    errors = [failure for _, stats in results if "error" in stats
              for failure in stats.get("attempt_errors", ())]
    receipts = [{"symbol": symbol, "attempt_errors": stats["attempt_errors"],
                 "counts": {key: stats[key] for key in ("created", "revised", "unchanged")}}
                for symbol, stats in results if "error" not in stats and stats.get("attempt_errors")]
    recovered = [symbol for symbol, stats in results if "error" not in stats and stats.get("attempt_errors")]
    return {"recovery_receipts": receipts, "partial_recovery": trace, "errors": errors, "recovered_on_retry": recovered, "expected": count, "processed": len(results),
            "failed": failed, "success": not failed, "dry_run": dry_run,
            "start": start.isoformat(), "end_exclusive": end.isoformat()}

def main():
    parser = argparse.ArgumentParser(description="Collect full MKD Yahoo EOD universe")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    result = collect_all(start=args.start, end=args.end,
                         batch_size=args.batch_size, delay=args.delay,
                         dry_run=args.dry_run)
    payload = json.dumps(result, indent=2)
    if args.output:
        pending = args.output.with_suffix(".tmp")
        pending.write_text(payload + "\n", encoding="utf-8")
        pending.replace(args.output)
    print(payload)
    if not result["success"]:
        raise SystemExit(1)

if __name__ == "__main__":
    main()
