# Inquiries
Status: implemented (Phase 1, 2026-12-02)

## Purpose
Quotation requests sent from the public website's contact form (`web/` `/contact`). Visitors
have no account. The admin sees them on the operations dashboard and marks them handled after
replying (by phone or email, outside the system). Owner decision 2026-12-02: "contact will go to
the admin dashboard".

## What the frontend expects (Phase 0)
`web/src/components/contact/inquiry-form.tsx` sends: `name` (required), `email` (required),
`company`, `phone`, `service` (a label such as "General inquiry"), `commodity`, `origin`,
`destination`, `temperature_range` (a label such as "Chilled (+2°C to +8°C)"), `volume`,
`timeline`, `message`; plus a honeypot field and a privacy checkbox (frontend only).

## Data model
`inquiries`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| name | varchar(200) | not null, trimmed |
| email | varchar(255) | not null, stored lower-cased |
| company | varchar(200) | nullable |
| phone | varchar(60) | nullable (free text: visitors type it any way) |
| service | varchar(200) | nullable |
| commodity | varchar(500) | nullable |
| origin | varchar(500) | nullable |
| destination | varchar(500) | nullable |
| temperature_range | varchar(100) | nullable |
| volume | varchar(200) | nullable |
| timeline | varchar(100) | nullable |
| message | text | nullable, max 5000 |
| status | varchar(20) | `new` \| `handled` (CHECK), default `new` |
| handled_by | uuid | fk users, nullable |
| handled_at | timestamptz | nullable |
| created_at, updated_at | timestamptz | |
Index on (status, created_at).

## Endpoints
| method | path | audience / roles | request | response | errors |
|---|---|---|---|---|---|
| POST | `/api/v1/client/inquiries` | **public**, rate-limited 5/hour per IP | `InquiryIn` (fields above; unknown fields → 422) | 201 `{message}` | 422, 429 |
| GET | `/api/v1/ops/inquiries` | admin | page, limit, `status`, `q` (name, email, company, commodity) | `Page[InquiryOpsOut]` newest first | 403 |
| POST | `/api/v1/ops/inquiries/{id}/handle` | admin | | `InquiryOpsOut` | 404, 409 `already_handled` |
| POST | `/api/v1/ops/inquiries/{id}/reopen` | admin | | `InquiryOpsOut` | 404, 409 `already_new` |

`InquiryOpsOut`: every column + `handled_by_name`.

## Business rules
1. Anyone can send an inquiry; no account and no token. Empty optional strings are stored as null.
2. Rate limit: 5 per hour per IP (429 `rate_limited` with `Retry-After`).
3. Only admins read and handle inquiries (dispatcher and accountant → 403).
4. Handling records who and when; reopening clears both.
5. Inquiries are never deleted.

## Events published / consumed
- `inquiry.received` {inquiry_id, name, email} after the insert commits. Phase 6
  (`notifications`) will add a dashboard notification / email to admins.

## Jobs
None.

## Frontend changes needed
- `web/`: the contact form posts to `POST /api/v1/client/inquiries` instead of the SQLite store;
  shows the backend's 422 field messages and the 429 message.
- Staff app: admin dashboard panel "Website inquiries" (DataTable: date, name, company,
  service, route, temperature, status; row opens a dialog with every field and email/phone
  links; "Mark handled" / "Reopen"). Permission `inquiries.view` = admin. Mock routes too.

## Acceptance criteria
- [x] Public POST stores the inquiry (`new`), trims and lower-cases email, empty strings → null; 201
- [x] Missing name / bad email / unknown field → 422
- [x] 6th inquiry from one IP within an hour → 429
- [x] Admin lists (newest first), filters by status, searches; dispatcher and accountant → 403
- [x] Handle sets handled_by/at; handling twice → 409; reopen clears them; reopen a new one → 409
- [x] Unknown id → 404
- [x] `inquiry.received` published after commit

## Open questions
- Should admins get an email for each new inquiry (Phase 6)?
- Convert an inquiry into a client account / order (later)?
