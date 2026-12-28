# Dated closes

For `morning_report.py --zone ZONE --research`, pass one JSON object with
`holdings_revision` (current private Git revision) and `listings` keyed by
instrument ID. Each value follows this example with fictional data.

```json
{
  "instrument_id": "XTSE:DEMO",
  "exchange": "XTSE",
  "currency": "CAD",
  "market_zone": "America/Toronto",
  "covered_through": "2026-12-17",
  "calendar_source": "https://example.org/calendar",
  "source": "https://example.org/prices",
  "retrieved_at": "2026-12-17T12:45:00Z",
  "basis": "split_adjusted_to_last_included_session",
  "sessions": [
    {"session":"2026-12-15","close_at":"2026-12-15T21:00:00Z","split_adjusted_close":"100"},
    {"session":"2026-12-16","close_at":"2026-12-16T21:00:00Z","split_adjusted_close":"106"}
  ]
}
```

Verify the calendar through the cutoff date in market time. Include every
session in order through the last completed close, even when a price is
missing. Omit unknown prices. Never label raw or dividend-adjusted prices
as split-adjusted. Include dated facts and opinions when available using
the existing `move_calc.evidence` fields. The report computes changes.
