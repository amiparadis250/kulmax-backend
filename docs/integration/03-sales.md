# 03. Sales linked to orders, correcting sales, truck list, client payments

Date: 2026-12-02 · Phase 3 of the integration brief · Status: done, **not committed** (the owner commits).

## Decisions (owner, 2026-12-02)
- A wrong sale can be **edited** (admin, accountant); who corrected it and when is kept.
- Clients **see their payments** and get a **"payment received"** notification.
- Defaults taken: the basic **truck list** comes forward from Phase 4 (so sales name real trucks);
  refunds / "refund needed", credit warning, overdue days stay deferred (Phase 6).

## Backend
| Change | Where |
|---|---|
| `vehicles`: plate (normalised, unique), type, in service / parked, active; list (all roles), add / edit (admin), park (admin, dispatcher). No temperature limits. | `features/vehicles/` |
| `sales`: record, list (filters + `total_amount`), get, **correct** (PATCH, `edited_by` / `edited_at`); payment for an order needs a confirmed / dispatched / delivered order; one-off sale needs an active truck; deposit can come before the truck | `features/sales/` |
| `orders.amount_paid_rwf`, moved by every sale and correction in the same transaction; `payment_status` / `balance_rwf` real; `payment_status` filter in SQL | `orders/models.py`, `orders/repository.py`, `orders/service.py` |
| `GET /ops/orders/{id}/payments` (all staff) and `GET /client/orders/{id}/payments` (own order only) | `sales/router_ops.py`, `sales/router_client.py` |
| Client order view: `amount_paid_rwf`, `balance_rwf`, `payment_status` once the price is visible | `orders/service.py` |
| Client money (ops list / detail) from real payments | `orders.service.client_order_stats` |
| `sale.recorded` → queued client email "Payment received for ORD-…" (balance or "fully paid") in the `notifications` log; printed in the dev console | `notifications/handlers.py`, `dev_email.show` |
| `orders.vehicle_id` FK to `vehicles` | migration `0010` |

## Staff app
- **Sales page rebuilt on the API** (it still ran on the old sample-data layer): filters (dates,
  truck, method), server paging, totals for the filter, CSV export of the whole filter,
  "Record sale", and **Correct** (pencil) on each row with an "edited" tag. Preview mode keeps
  the old screen.
- **Order page → Payment card:** a Correct button on each payment; "(edited)" next to the name.
- Sale dialog has an edit mode (`PATCH /ops/sales/{id}`); toasts say "Sale corrected".
- Types for sales and trucks generated; mock has the PATCH route; new smoke test for the page.
- Real areas now: `users,clients,inquiries,orders,sales,vehicles,notifications/feed`.

## Portal
- Order page → **Payment**: agreed price, paid so far, still to pay (or "fully paid"), and each
  payment (date, method, reference, amount).

## Checks run
- Backend: lint + mypy clean; **221 tests pass** (193 before).
- Staff app: typecheck, lint clean; **82 tests pass**; `next build` with the real areas above OK.
- Portal: typecheck clean; `next build` OK.
- End to end on the running API: **22/22** Phase 3 checks:
  - trucks: add (admin), dispatcher can't add, park (dispatcher), accountant can't park, accountant reads the list
  - deposit with no truck → partly paid, balance shown to dispatcher and client, client payment list (no staff fields)
  - payment-received email printed in the dev console with the balance
  - balance payment → paid; accountant corrects the deposit → edited-by recorded, totals follow
  - dispatcher sees the order's payments but gets 403 on the sales list
  - one-off sale needs a truck; payment on a pending order refused; future date refused
  - filter by truck with total; orders `payment_status` filter; client totals include payments
  - Phases 1 and 2 re-run: 32/32 and 30/30.
- **Not done:** clicking through in a browser.

## Left / pending
- Emails are queued, not sent: the email provider and sending worker come in Phase 6.
- Fleet page in hybrid mode: trucks are real now but sensors / readings are still mocked, so mock
  sensors point at mock truck ids (trucks show "no sensor") until Phase 4.
- Deferred: refunds and "refund needed", credit warning at confirm, overdue days, handoff notifications.
- Dev data: the E2E runs added demo trucks, orders and sales on the demo accounts.
