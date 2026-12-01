# 0008. Owner role (read-only)

Date: 2026-11-29 · Status: superseded by 0009 (the owner role was removed)

## Context
The business owner wants to see how Kulmax is doing (sales, operations and every report) by day,
week, month and year, without running daily operations. An admin account would work but also
lets them change everything (confirm orders, edit limits, deactivate users), possibly by accident,
and mixes their actions into the staff audit trail.

## Decision
1. New role `owner` (migration `0005`). It is **read-only**: every write route stays as in
   ADR 0007, so the owner gets 403 on all of them.
2. Read-only role groups in `core/roles.py`, used on GET routes only:
   - `FLEET_READERS` = OPERATIONS + owner
   - `SALES_READERS` = FINANCE + owner
   - `REPORT_READERS` = MANAGERS + owner
   - `ALL_ROLES` now includes owner.
3. Changes to the ADR 0007 table (everything else: owner → 403):

| Permission | Owner | Backend |
|---|---|---|
| `dashboard.view` | yes | `GET /ops/dashboard`: all sections (fleet and sales) |
| `orders.view`, `messages.read`, `clients.view` | yes | already ALL_ROLES |
| `fleet.view` | yes | readings, sensors (read), incidents (read), limit history, offline periods: FLEET_READERS |
| `sales.view` | yes | `GET /ops/sales[/{id}]`: SALES_READERS (POST stays FINANCE) |
| `reports.all`, `reports.sales` | yes | orders / temperatures / incidents / offline-periods reports: REPORT_READERS; sales report: SALES_READERS |
| `admin.*` | no | user, vehicle, sensor and settings admin stay ADMINS |

4. The notification feed shows the owner the same entries as operations roles (orders, client
   messages, incidents). Marking a feed entry read is personal state, not a business change, so
   it is allowed. The notification log (`GET /ops/notifications/log`) is a report: REPORT_READERS.
5. The owner's dashboard in the operations app is built from the report endpoints for a chosen
   period (today, this week, this month, this year) compared with the same span of the previous
   period. No new endpoint is needed.

## Consequences
- Every role-restricted GET route gets an owner → 200 test; every write route an owner → 403 test.
- Revenue is available; **profit is not**, because the system records no costs. Expenses would be
  a separate feature (open).
- Not decided: whether the owner receives WhatsApp/email incident alerts (draft: no; alerts go to
  managers and admins, see `notifications.md`).
