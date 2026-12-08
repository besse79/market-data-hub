# MKD observation and calendar API contract

## Observed bars

`GET /v1/observations/bars?instrument_id=…&start=YYYY-MM-DD&end=YYYY-MM-DD&as_of=RFC3339`
returns observable Yahoo EOD rows for research. The route requires a unique Yahoo identifier valid at `as_of`, an EUR/USD currency, completed prior UTC session dates, valid OHLCV shape, and publication/availability no later than the cutoff. It returns HTTP 200 with an empty `items` list when no observations qualify, HTTP 409 for an ambiguous active identifier, and HTTP 422 for invalid or oversized requests. Consumers must treat an empty list as ineligible.

The response retains `point_in_time_verified=false` and `paper_eligible=false`. It does not certify or change the source row. `instrument_identity` contains the exact identifier valid at the cutoff: instrument UUID, provider, source symbol, MIC, currency, and validity interval. Every item includes provider, revision, `published_at`, `first_available_at`, `ingested_at`, and `quality_status`; `observed_at` remains an alias of `first_available_at` for existing consumers. The caller must preserve these fields and must not infer a missing `source_version`.

`GET /v1/bars` remains the certified-data route and returns only `quality_status=valid`. It also returns the unique provider identity and validity interval at `as_of`. Observed/staged results cannot make that route eligible.

## Exchange calendar

`GET /v1/calendars/sessions?mic=XNAS&start=YYYY-MM-DD&end_exclusive=YYYY-MM-DD` returns the exchange sessions for the requested half-open date interval. The response includes the normalized MIC, calendar name, `calendar_source=exchange_calendars`, installed library version, and items with ISO session dates and timezone-aware UTC `opens_at`/`closes_at` values. Unsupported MICs and invalid or oversized ranges return HTTP 422.

The calendar describes venue sessions only. It does not claim that a particular security traded on every venue session. Consumers still check identifier validity, complete observed bars, and documented suspensions or corporate actions. Any missing expected bar fails closed; no interpolation or carry-forward is performed.
