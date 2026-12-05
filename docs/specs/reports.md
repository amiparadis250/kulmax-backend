# Reports
Status: implemented (JSON; CSV is built by the operations app from the rows)

## Phase 5 note (2026-12-05)
`/reports/offline-periods` is built from **No data** incidents (type `offline`): start =
`opened_at`, end = `recovered_at` (still open → counts until now). Rows carry the incident id
instead of a sensor id.

## Purpose
Read-only aggregations with date filters and CSV export, for admins. Owns no
tables; reads only through other features' services.

## Data model
None.

## Endpoints
Orders, temperatures, incidents and offline-periods reports: admin. Sales report:
admin, accountant (ADR 0007/0009).
All take `from` (required) and `to` (default: today): dates, inclusive, interpreted in
Africa/Kigali. JSON only: the operations app builds CSV files from the returned rows (a server
`format=csv` export is deferred). Each report returns at most 10,000 rows.
| method | path | extra filters | JSON response |
|---|---|---|---|
| GET | `/api/v1/ops/reports/orders` | status, service_type, vehicle_id | rows + counts by status / service type (rows: the order list fields plus `confirmed_at`, `dispatched_at`, `delivered_at`, `rejected_at`, `cancelled_at`, `rejection_reason`, for lead times and outcomes) |
| GET | `/api/v1/ops/reports/sales` | vehicle_id, payment_method | rows + totals by vehicle, by payment method, grand total |
| GET | `/api/v1/ops/reports/temperatures` | vehicle_id (required), `bucket` (`raw`\|`15m`\|`1h`\|`1d`, default `1h`; aligned on Kigali midnight) | per bucket: min / avg / max, reading count |
| GET | `/api/v1/ops/reports/incidents` | type, status (repeatable), vehicle_id | rows + counts by type, mean time to acknowledge / resolve |
| GET | `/api/v1/ops/reports/offline-periods` | vehicle_id | rows + total offline duration per vehicle |
Errors: 403 for staff, 422 `invalid_range` for `from > to`, 422 `range_too_long` over 366 days.

## Business rules
1. Staff get 403 on every report; the accountant gets 403 on every report except sales.
2. Date filters use Kigali day boundaries converted to UTC (`core.time.business_day_start_utc`).
3. Amounts and temperatures are JSON numbers. Temperature buckets are computed in the database
   (`date_bin`), avg rounded to 0.1 °C. An offline period still open counts until now.
4. (Deferred) server-side CSV, streamed.
5. Reports never query other features' tables directly.

## Events published / consumed
None.

## Jobs
None.

## Acceptance criteria
- [x] Staff → 403 on every report; admin → 200; accountant → 200 on sales only
- [x] Each report respects `from`/`to` at Kigali midnight boundaries
- [ ] (deferred, built in the app) CSV export has a header row, correct content type and filename
- [x] Sales totals match the sum of rows
- [x] Temperature buckets compute min/avg/max correctly
- [x] `from > to` → 422

## Open questions
- Exact columns wanted in each CSV? Excel-friendly (UTF-8 BOM, `;` separator)?
- PDF export needed?
- Scheduled reports by email (e.g. weekly temperature summary for audits)?
