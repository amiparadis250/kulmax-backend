# Sales
Status: implemented (Phase 3, 2026-12-02); client, category and estimated distance added 2026-12-06

## Purpose
A sale is **money received**, entered by hand. It is either a **payment for an order** (a
deposit, the balance, or the whole price; several per order) or a **one-off sale** with no order
(a cash job). Each order's payment status is worked out from its linked sales. No invoices and
no EBM for now (owner decision 2026-12-01).

## What the frontend expects (Phase 0)
Staff app `pending-types.ts` (`SaleRead`, `SaleCreate`, `SalePage`), mock rules
(`createSale`, `salesFiltered`), `record-sale-dialog.tsx` (opens prefilled from an order:
origin = pickup, destination, truck, amount = balance), `order-payments.tsx`
(`GET /ops/orders/{id}/payments`), accountant "Delivered, not paid" (`GET /ops/orders?status=delivered&payment_status=unpaid,partly_paid`).
Field names below follow it (owner: frontend naming wins).

## Data model
`sales`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| sale_date | date | not null, Kigali business date, not in the future |
| order_id | uuid | fk orders, nullable (null = one-off sale), indexed |
| client_id | uuid | fk clients, nullable; copied from the order (never sent by the frontend) |
| origin | varchar(255) | not null |
| destination | varchar(255) | not null |
| vehicle_id | uuid | fk vehicles, nullable; **required for a one-off sale**; defaults to the order's truck |
| amount | numeric(12,2) | > 0 (CHECK); RWF; JSON number in the API |
| currency | char(3) | always `RWF` |
| payment_method | varchar(20) | `cash` \| `mobile_money` \| `bank_transfer` \| `cheque` \| `other` |
| payment_reference | varchar(100) | nullable (MoMo / bank reference) |
| account_id | uuid | fk money_accounts, nullable: the money account it was received into (finance.md, 2026-12-14); must be active when chosen. `SaleRead` adds `account_id`, `account_name` |
| note | text | nullable, ≤ 2000 |
| recorded_by | uuid | fk users; the caller, never sent |
| edited_by, edited_at | uuid fk users, timestamptz | nullable; set when a sale is corrected |
| created_at, updated_at | timestamptz | |
Indexes: sale_date, order_id, vehicle_id.

`orders` gains `amount_paid_rwf numeric(12,2) not null default 0`: the sum of the order's sales,
kept in step by `sales` (through `orders.service`, same transaction), so lists can filter and
sort by payment status in the database.

## Payment status (per order, computed by the backend)
`paid` = `amount_paid_rwf`, `price` = `agreed_price_rwf`:
| status | when |
|---|---|
| `unpaid` | paid = 0 |
| `partly_paid` | 0 < paid < price (or paid > 0 with no price) |
| `paid` | paid = price |
| `overpaid` | paid > price (shown as "to check") |
`balance_rwf` = price − paid (null without a price; negative when overpaid).

## Endpoints (`/api/v1/ops`, tag `ops-sales`)
| method | path | roles | request | response | errors |
|---|---|---|---|---|---|
| GET | `/ops/sales` | admin, accountant | page, limit, `from`, `to` (sale_date), `vehicle_id`, `order_id`, `payment_method` | `SalePage` = `Page[SaleRead]` + `total_amount` (for the whole filter) | 403 |
| POST | `/ops/sales` | admin, accountant | `SaleCreate` {sale_date, origin, destination, vehicle_id?, order_id?, amount, payment_method, payment_reference?, note?} | 201 `SaleRead` | 404 order / vehicle, 422 |
| GET | `/ops/sales/{id}` | admin, accountant | | `SaleRead` | 404 |
| PATCH | `/ops/sales/{id}` | admin, accountant | `SaleUpdate` (any create field; `order_id: null` unlinks) | `SaleRead` | 404, 422 |
| GET | `/client/orders/{id}/payments` | the client (own order; other → 404) | page, limit | `Page[PaymentClientOut]` {id, sale_date, amount, payment_method, payment_reference} | 404 |
| GET | `/ops/orders/{id}/payments` | all staff (whoever sees the order) | page, limit | `Page[SaleRead]` oldest first | 404 |

`SaleRead` (exact frontend shape): id, sale_date, origin, destination, vehicle_id,
vehicle_plate, order_id, order_reference, amount, currency, payment_method, payment_reference,
note, recorded_by, recorded_by_name, edited_at, edited_by_name, created_at.

## Business rules
1. Only admin and accountant record or list sales; the dispatcher gets 403 (but sees each
   order's payment status, paid and balance on the order).
2. A payment for an order needs the order to be `confirmed`, `dispatched` or `delivered`
   (it has a price); otherwise 422 `order_not_payable`. `client_id` is copied from the order.
3. A one-off sale (no order) needs a truck; a payment for an order may come before the truck
   is known (deposit), and defaults to the order's truck when it has one.
4. `amount` > 0 and ≤ 1 000 000 000; `sale_date` not after today (Kigali).
5. Recording a payment updates the order's `amount_paid_rwf` in the same transaction.
6. `recorded_by` = the caller. A wrong sale is **corrected** with PATCH (owner decision
   2026-12-02): `edited_by` / `edited_at` are recorded, and the paid totals of the old and new
   order move with it. Sales are never deleted.
7. Overpaying is allowed (status `overpaid`, to check); nothing blocks a payment.

## What else changes
- **Orders:** `amount_paid_rwf`, `balance_rwf`, `payment_status` become real; the
  `payment_status` list filter works in the database. `GET /ops/orders/{id}/payments` returns the
  order's sales.
- **Clients (ops):** list `owed_rwf` and detail `totals.paid_rwf` / `owed_rwf` / `open_rwf`
  use real payments (owed = balance on delivered orders; open = balance on confirmed +
  dispatched).
- **Client portal** (owner decision 2026-12-02): once the price is visible the client sees
  `amount_paid_rwf`, `balance_rwf`, `payment_status` and the list of payments, and each payment
  queues a "payment received" email (`notifications`, template `payment_received`; sent by the
  Phase 6 email worker, printed in the dev console meanwhile).

## Events published / consumed
- `sale.recorded` {sale_id, order_id, client_id, amount, sale_date, payment_method} →
  `notifications` queues the client's "payment received" email. Handoff notifications: Phase 6.

## Frontend changes needed
- Staff app: sales types generated; the workspace Sales page rebuilt on `/ops/sales` (filters,
  paging, total, CSV, record, correct); "Correct" on the order's Payment card.
- Portal: Payment section on the order page.

## Acceptance criteria
- [x] Admin and accountant record and list sales; `recorded_by` is the caller; dispatcher → 403
- [x] Payment on an order: deposit → `partly_paid`, balance → `paid`, more → `overpaid`; balance and paid right on list and detail
- [x] Payment on a pending / rejected / cancelled order → 422 `order_not_payable`; unknown order → 404
- [x] One-off sale without a truck → 422; payment for an order without a truck → OK
- [x] Amount ≤ 0, future date, unknown method, unknown field → 422; amount round-trips exactly
- [x] List filters (dates, truck, order, method) and `total_amount` for the whole filter
- [x] `GET /ops/orders/{id}/payments` lists the order's payments oldest first, for every staff role
- [x] Orders `payment_status` filter (e.g. delivered + unpaid / partly paid) works in the database
- [x] Client list / detail money uses real payments
- [x] `sale.recorded` published

- [x] A wrong sale is corrected; edited_by / edited_at set; old and new order totals follow
- [x] Client sees payments on their order (other client → 404) and a payment-received email is queued

## Client, category and estimated distance (owner decisions 2026-12-06)
Every sale can say **who paid**, **what kind of goods** it was for, and **roughly how far** the trip was.

**Client.** A payment for an order takes the order's client: its account (`client_id`) when the
order has one, otherwise the order's company or contact name and phone (copied into
`client_name` / `client_phone`). Sending client fields together with `order_id` → 422
`client_from_order`. A one-off sale names the client one of two ways, or not at all: an
existing client account (`client_id`, must exist; unknown → 422) **or** a typed `client_name`
(+ optional `client_phone`) for a walk-in without an account; both at once → 422.
`SaleRead.client_name` is the account's company name (or full name) for an account, else the
typed or copied name.

**Category.** Admin-and-accountant-managed list (`sale_categories`): whoever records sales
manages categories (owner, 2026-12-06). Seeded: Fresh, Frozen, Chilled, Dry. Names are unique
ignoring case (409 `category_exists`), 1–60 characters. Never deleted: a category in use is
**deactivated**; it stays on old sales but can't be chosen for new ones. **Required on every new
sale**; sales recorded before 2026-12-06 have none. Choosing an unknown or inactive category →
422 on `category_id` (an inactive one already on the sale may stay when correcting it).

**Estimated distance.** `estimated_distance_km`: a rough trip distance typed by staff, **not an
exact or measured distance** (owner, 2026-12-06), optional, 0 < km ≤ 5000,
one decimal. No map lookup (owner: typed in km for now).

`sales` gains: `category_id` uuid fk sale_categories (nullable, indexed), `client_name`
varchar(255) null, `client_phone` varchar(30) null, `estimated_distance_km` numeric(6,1) null (CHECK
> 0 and ≤ 5000). Existing payments on orders without an account get the order's name and phone
copied in by the migration.

`sale_categories`: id, name varchar(60) (unique on lower(name)), is_active (default true),
created_at, updated_at.

| method | path | roles | request | response | errors |
|---|---|---|---|---|---|
| GET | `/ops/sale-categories` | admin, accountant | `include_inactive` (default false) | `SaleCategoryRead[]` {id, name, is_active, sales_count}, by name | 403 |
| POST | `/ops/sale-categories` | admin, accountant | {name} | 201 `SaleCategoryRead` | 409 `category_exists`, 422 |
| PATCH | `/ops/sale-categories/{id}` | admin, accountant | {name?, is_active?} | `SaleCategoryRead` | 404, 409, 422 |

`SaleCreate` / `SaleUpdate` gain `category_id` (required on create), `client_id?`,
`client_name?`, `client_phone?`, `estimated_distance_km?`. `SaleRead` gains `client_id`, `client_name`,
`client_phone`, `category_id`, `category_name`, `estimated_distance_km`. `GET /ops/sales` gains filters
`category_id` and `client_id`. The client portal's payment view does not change.

- [x] Category required on a new sale; unknown or inactive → 422; categories listed, added, renamed, deactivated by admin and accountant; duplicate name → 409; dispatcher → 403
- [x] One-off sale with a client account, with a typed name, or with nobody; both → 422
- [x] Payment for an order takes the order's client (account, or its copied name); client fields with an order → 422
- [x] Estimated distance optional, ≤ 0 or > 5000 → 422; returned as a number
- [x] List filters by category and client

## Open questions
- Deferred to Phase 6 (owner, 2026-12-01/02): refunds and "refund needed", credit warning at
  confirm, overdue days, staff handoff notifications.
