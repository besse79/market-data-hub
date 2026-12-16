from datetime import date
import pytest
from app.collect_all import collect_all

START = date(2025, 1, 1)
END = date(2025, 2, 1)

def test_batches_cover_all_instruments_without_skips():
    calls = []
    def fake(**kwargs):
        calls.append((kwargs["offset"], kwargs["limit"]))
        return [(str(i), {"created": 1}) for i in range(kwargs["offset"], kwargs["offset"] + kwargs["limit"])]
    result = collect_all(start=START, end=END, count=806, batch_size=100, delay=0, collect=fake)
    assert calls == [(i, min(100, 806-i)) for i in range(0, 806, 100)]
    assert result["expected"] == result["processed"] == 806
    assert result["success"]

def test_failure_is_reported():
    result = collect_all(start=START, end=END, count=1, collect=lambda **_: [("A", {"error": True})])
    assert result["failed"] == ["A"]
    assert not result["success"]

def test_incomplete_batch_fails_closed():
    with pytest.raises(RuntimeError, match="universe changed"):
        collect_all(start=START, end=END, count=2, collect=lambda **_: [])

@pytest.mark.parametrize("kwargs", [
    {"count": 0}, {"batch_size": 0, "count": 1},
    {"delay": -1, "count": 1}, {"start": END, "end": START, "count": 1}
])
def test_invalid_parameters(kwargs):
    args = {"start": START, "end": END, "count": 1, "collect": lambda **_: []}
    args.update(kwargs)
    with pytest.raises(ValueError):
        collect_all(**args)


@pytest.mark.parametrize("temporary,dry,number,ok", [
    (True, False, 1, True), (True, False, 1, False), (False, False, 1, False),
    (True, True, 1, False), (True, False, 9, False)])
def test_partial_recovery(monkeypatch, temporary, dry, number, ok):
    monkeypatch.setattr("time.sleep", lambda _: None)
    calls = []
    def collect(**kwargs):
        rows = [("DONE", {"created": 1})]
        for i in range(number):
            errors = [dict(symbol=str(i), instrument_id=str(i), mic="XPAR", currency="EUR",
                           temporary=temporary, attempt=n) for n in (1, 2)]
            rows.append((str(i), {"error": True, "attempt_errors": errors}))
        return rows
    def retry(error, **params):
        calls.append(error["symbol"])
        assert params["start"] == START and params["end"] == END
        return {"created": 0, "revised": 0, "unchanged": 5} if ok else {"error": True, "attempt_errors": [error]}
    report = collect_all(start=START, end=END, count=number+1, collect=collect,
                         recover=retry, dry_run=dry)
    assert report["success"] is ok
    assert report["processed"] == number+1
    assert calls == (["0"] if temporary and not dry and number == 1 else [])
    assert len(report["partial_recovery"]) == len(calls)
    assert report["recovered_on_retry"] == (["0"] if ok else [])
    if ok:
        assert report["errors"] == []
        assert len(report["recovery_receipts"][0]["attempt_errors"]) == 2
    if calls and not ok:
        assert [x["attempt"] for x in report["errors"]] == [1, 2, 3]

def test_recovered_checkpoint_does_not_conceal_residual_failure():
    one = {"symbol": "ONE", "attempt": 1}
    other = {"symbol": "OTHER", "attempt": 1}
    def collect(**kw):
        return [("ONE", dict(created=1, unchanged=4, revised=0, attempt_errors=[one])),
                ("OTHER", dict(error=True, attempt_errors=[other]))]
    result = collect_all(start=START, end=END, count=2, collect=collect)
    assert result["errors"] == [other] and not result["success"]
    assert result["recovery_receipts"][0]["attempt_errors"] == [one]
    assert result["failed"] == ["OTHER"]
