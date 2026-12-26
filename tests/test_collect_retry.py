from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app import collector


START = date(2026, 11, 28)
END = date(2026, 12, 5)
IDENT = SimpleNamespace(symbol="SPY", instrument_id="id", currency="USD", mic="XNYS")


def test_temporary_retries_only_the_failed_identity(monkeypatch):
    outcomes = Mock(side_effect=[TimeoutError("provider timeout"), {"created": 1}])
    monkeypatch.setattr(collector, "collect_one", outcomes)
    monkeypatch.setattr(collector.time, "sleep", Mock())
    db = Mock()

    result = collector.collect_checkpoint(db, IDENT, start=START, end=END, dry_run=False, retry_delay=3)

    assert result["created"] == 1
    assert result["attempt_errors"][0]["message"] == "provider timeout"
    expected = call(db, instrument_id="id", symbol="SPY", currency="USD", mic="XNYS", start=START, end=END, dry_run=False, partial=True)
    assert outcomes.call_args_list == [expected, expected]
    assert db.mock_calls == [call.rollback(), call.commit()]


@pytest.mark.parametrize("exc", [ValueError("invalid volume"), collector.IncompleteYahooCandle("SPY", START)])
def test_quality_failures_are_reported_without_retry(monkeypatch, exc):
    collect_one = Mock(side_effect=exc)
    monkeypatch.setattr(collector, "collect_one", collect_one)
    db = Mock()

    result = collector.collect_checkpoint(db, IDENT, start=START, end=END, dry_run=False, retry_delay=3)

    assert result["error"]
    assert result["attempt_errors"][0]["temporary"] is False
    collect_one.assert_called_once()
    assert db.mock_calls == [call.rollback()]


def test_latest_incomplete_candle_remains_failed_after_bounded_retry(monkeypatch):
    collect_one = Mock(side_effect=collector.IncompleteYahooCandle("SPY", date(2026, 12, 4)))
    monkeypatch.setattr(collector, "collect_one", collect_one)
    monkeypatch.setattr(collector.time, "sleep", Mock())
    db = Mock()

    result = collector.collect_checkpoint(db, IDENT, start=START, end=END, dry_run=False, retry_delay=3)

    assert result["error"]
    assert [error["attempt"] for error in result["attempt_errors"]] == [1, 2]
    assert db.mock_calls == [call.rollback(), call.rollback()]
