# Orders
Status: implemented for Phase 2 (2026-12-02) · dispatch/delivery: Phase 5

## Purpose
Shipment requests. Clients create them on the portal; staff handle them (confirm with a price,
reject, cancel; Phase 5: dispatch with a truck, deliver). Staff can also create an order for a
client who calls or walks in, with or without a client account. Goods are free-text lines; no
inventory. Each order carries its own **temperature limits** (owner decision 2026-11-30: limits
belong to the order, not the truck) and its **agreed price** (payments: Phase 3).

## What the frontend expects (Phase 0)
- Staff app: `src/integrations/types/pending-types.ts` (`OrderOpsListOut`, `OrderOpsOut`,
  `OrderOpsCreate`, `OrderOpsUpdate`, `OrderStatusChange`, `OrderListPendingFilters`), mock rules
  in `src/integrations/mock/server.ts` (`createOrder`, `updateOrder`, `changeStatus`). Field names
  below follow it (owner decision: frontend naming wins).
- Confirm dialog collects `collection_date`, `driver_name`, `driver_phone`, `agreed_price_rwf`
  and, for cold chain, `min_temp_c` / `max_temp_c` (prefilled from the client's request).
- Portal (`web/`): rebuilt in this phase on `/client/orders` (old SQLite "shipping requests" go).

## Data model
`orders`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| reference | varchar(20) | unique, `ORD-<year>-<seq 4+ digits>` (Kigali year) |
| client_id | uuid | fk clients, nullable (only staff orders for someone without an account), indexed |
| source | varchar(20) | `client_portal` \| `staff` |
| created_by_staff_id | uuid | fk users, nullable; set when source = staff |
| contact_name | varchar(255) | not null; prefilled from the client |
| company_name | varchar(255) | nullable; prefilled for business clients |
| contact_phone | varchar(30) | not null, E.164 |
| service_type | varchar(20) | `cold_chain` \| `other` |
| pickup_location | varchar(255) | not null |
| destination | varchar(255) | not null |
| requested_collection_date | date | nullable; what the client asks for |
| collection_date | date | nullable; set by staff, required to confirm |
| min_temp_c, max_temp_c | numeric(5,2) | both null (other goods) or both set, −40…30, min < max (CHECK); **required for cold chain at creation** |
| client_notes | text | nullable; visible to both sides |
| internal_notes | text | nullable; **staff only, never on `/client` routes or client events** |
| agreed_price_rwf | numeric(12,2) | nullable until confirmed; > 0 |
| driver_name | varchar(120) | nullable; set at confirm |
| driver_phone | varchar(30) | nullable, E.164; set at confirm |
| vehicle_id | uuid | nullable, **unused until Phase 5** (FK to vehicles added with that table, Phase 4) |
| received_by_name | varchar(120) | nullable, unused until Phase 5 |
| collection_lat, collection_lng, delivery_lat, delivery_lng | numeric(9,6) | nullable, unused until Phase 5 |
| status | varchar(20) | `pending` \| `confirmed` \| `dispatched` \| `delivered` \| `rejected` \| `cancelled` |
| rejection_reason | text | required when rejected; shown to the client |
| cancellation_reason | text | optional |
| confirmed_at, dispatched_at, delivered_at, rejected_at, cancelled_at | timestamptz | set on transition |
| created_at, updated_at | timestamptz | |
Indexes: (status, created_at), client_id, collection_date.

`order_lines`: id, order_id (fk, cascade), position int, description varchar(500), quantity
varchar(100) (free text, e.g. "20 boxes"), timestamps. 1–50 per order.

`order_reference_counters`: {year int pk, last_value int}, row-locked (`SELECT … FOR UPDATE`).

## Status flow (Phase 2)
| from → to | who | requirements |
|---|---|---|
| pending → confirmed | OPERATIONS (admin, dispatcher) | `collection_date` (not before today), `driver_name`, `driver_phone`, `agreed_price_rwf` > 0; cold chain: `min_temp_c` < `max_temp_c` |
| pending → rejected | OPERATIONS | `reason` 1–1000 chars (stored as `rejection_reason`, shown to the client) |
| pending → cancelled | the client (own order) or OPERATIONS | reason optional |
| confirmed → cancelled | OPERATIONS only | reason optional |
| confirmed → dispatched, dispatched → delivered | — | **Phase 5**; until then 422 `invalid_status_transition` |
Anything else → 422 `invalid_status_transition`, `details: {from, to, allowed}`. Missing
requirements → 422 `missing_fields`, `details: {fields: [...]}` (the confirm dialog reads it).
`delivered`, `rejected`, `cancelled` are final.

## Endpoints: client portal (`/api/v1/client/orders`, tag `client-orders`)
Client token; every query filtered by the token's client id; another client's order → **404**.
Request bodies forbid unknown fields.
| method | path | request | response | errors |
|---|---|---|---|---|
| POST | `/client/orders` | `OrderClientCreate` {service_type, pickup_location, destination, requested_collection_date?, client_notes?, contact_name?, company_name?, contact_phone?, min_temp_c?, max_temp_c? (required for cold chain), lines[1–50] {description, quantity}} | 201 `OrderClientOut` | 403 `email_not_verified`, 422 |
| GET | `/client/orders` | page, limit, `status` (multi), `from`, `to` (created, Kigali) | `Page[OrderClientListOut]` | |
| GET | `/client/orders/{id}` | | `OrderClientOut` | 404 |
| PATCH | `/client/orders/{id}` | create fields, all optional; `lines` replaces all | `OrderClientOut` | 404, 422 `order_not_editable` |
| POST | `/client/orders/{id}/cancel` | {reason?} | `OrderClientOut` | 404, 422 `invalid_status_transition` |

`OrderClientListOut`: id, reference, status, service_type, pickup_location, destination,
requested_collection_date, collection_date, goods_summary, agreed_price_rwf (see below),
unread_messages (staff messages not read by the client), created_at, updated_at.
`OrderClientOut` adds: contact fields, client_notes, min_temp_c, max_temp_c, lines,
rejection_reason, cancellation_reason, confirmed/dispatched/delivered/rejected/cancelled_at, and
`vehicle_plate`, `driver_name`, `driver_phone` **only when dispatched or delivered** (null otherwise).
`agreed_price_rwf` is shown once the order is confirmed (null while pending, rejected, or
cancelled before confirmation). Never declared: internal_notes, created_by_staff_id, vehicle_id,
payment fields.

## Endpoints: operations (`/api/v1/ops/orders`, tag `ops-orders`)
GET: ALL_ROLES. POST, PATCH, `/status`: OPERATIONS. `agreed_price_rwf` in PATCH: MANAGERS (admin).
| method | path | request | response | errors |
|---|---|---|---|---|
| GET | `/ops/orders` | page, limit, `status` (multi), `service_type`, `source`, `client_id`, `vehicle_id`, `from`, `to` (created, Kigali), `collection_from`, `collection_to`, `has_unread`, `payment_status` (multi), `q` (reference, contact, company) | `Page[OrderOpsListOut]` newest first | |
| POST | `/ops/orders` | `OrderOpsCreate`: `client_id?` (prefills contact) else `contact_name` + `contact_phone` required; `company_name?`, `service_type`, `pickup_location`, `destination`, `requested_collection_date?`, `client_notes?`, `internal_notes?`, `lines`, `min_temp_c?`/`max_temp_c?` | 201 `OrderOpsOut` | 404 client, 422 |
| GET | `/ops/orders/{id}` | | `OrderOpsOut` | 404 |
| PATCH | `/ops/orders/{id}` | `OrderOpsUpdate` (create fields minus client_id, + `collection_date`, `driver_name`, `driver_phone`, `agreed_price_rwf`) | `OrderOpsOut` | 403, 422 `order_not_editable` |
| POST | `/ops/orders/{id}/status` | `OrderStatusChange` {status, reason?, collection_date?, driver_name?, driver_phone?, min_temp_c?, max_temp_c?, agreed_price_rwf?} | `OrderOpsOut` | 422 `invalid_status_transition`, 422 `missing_fields` |
| GET | `/ops/orders/{id}/payments` | page, limit | `Page[SaleRead]`: **Phase 3** (empty page until then) | 404 |

`OrderOpsListOut` (exact frontend shape): id, reference, status, source, service_type, client_id,
contact_name, company_name, contact_phone, pickup_location, destination,
requested_collection_date, collection_date, vehicle_id, vehicle_plate, driver_name,
driver_phone, min_temp_c, max_temp_c, unread_messages (client messages not read by staff),
goods_summary (`"<first line> (<qty>) +N more"`), agreed_price_rwf, amount_paid_rwf,
balance_rwf, payment_status, delivered_at, created_at, updated_at.
`OrderOpsOut` adds: client_notes, internal_notes, lines, rejection_reason, cancellation_reason,
confirmed_at, dispatched_at, rejected_at, cancelled_at, created_by_staff_id,
client {id, type, full_name, company_name, email, phone} | null.
Money and °C are JSON numbers. **Phase 3 (sales.md):** `orders.amount_paid_rwf` (kept in step
by `sales`) drives `amount_paid_rwf`, `balance_rwf`, `payment_status` and the `payment_status`
filter; `/payments` lists the order's sales. **Payment fields in Phase 2 (history):** no sales exist yet, so
`amount_paid_rwf` = 0, `balance_rwf` = agreed price (null without one), `payment_status` =
`unpaid`; Phase 3 computes them from linked sales (same field names, no frontend change).

## Clients (ops) extras, now that orders exist (clients.md, ADR 0006)
- `GET /ops/clients` rows add `orders_count` and `owed_rwf` (`ClientListOpsOut`).
- `GET /ops/clients/{id}` returns `ClientDetailOpsOut`: profile + `order_counts` by status +
  20 most recent orders (`OrderOpsListOut`) + `totals` {ordered_rwf, paid_rwf, owed_rwf, open_rwf}.
  Until Phase 3, paid = 0 (so owed = agreed prices of delivered orders, i.e. 0 before Phase 5).
Computed through `orders.service`, never by querying `orders` from `clients`.

## Business rules
1. Clients must be logged in, active and **email-verified** to create orders (403 `email_not_verified`).
2. Client orders: `source = client_portal`, `client_id` from the token, contact fields default
   from the profile (the client may override them for this order).
3. Clients never set status, price, driver, vehicle, collection_date, internal_notes, source,
   client_id (unknown fields → 422).
4. Client edits and cancels only while `pending` (422 `order_not_editable` /
   `invalid_status_transition`). Staff edit while `pending` or `confirmed`; after that only
   `internal_notes` and (admin) `agreed_price_rwf` until the order is rejected/cancelled.
5. `agreed_price_rwf`: entered by the dispatcher or admin **at Confirm** (required); changed
   afterwards only by the admin (PATCH; dispatcher → 403). Owner decision 2026-12-01.
6. Temperature limits: required for `cold_chain` at creation (the client's range); confirm may
   adjust them; `other` → both null (switching to `other` clears them).
7. `requested_collection_date` and `collection_date` cannot be before today (Kigali) when set or
   changed (422 `date_in_past`), for clients and staff alike (owner, 2026-12-02). A date that is
   sent unchanged is not re-checked, so an old pending order can still be edited.
8. Phones are normalised to E.164 (`07…` → `+2507…`), same as client accounts.
9. References are sequential per Kigali calendar year, never reused, safe under concurrency.
10. `internal_notes` never appear in any `/client` response, client event payload or client email.
11. Lines: 1–50, description ≤ 500, quantity ≤ 100 chars, both required.

## Service interface
- `get_client_order(session, client_id, order_id)` (404 if not owned), `get_order(session, id)`,
  `thread_state(order) -> open | closed`, `client_id_of(order_id)` — used by `order_messages`
- `order_counts_for_client`, `recent_orders_for_client`, `client_order_stats` — used by `clients`

## Events published / consumed
- `order.created` {order_id, reference, source, client_id, actor_type, actor_id}
- `order.status_changed` {order_id, reference, client_id, old_status, new_status,
  actor_type (`client`|`staff`), actor_id, reason}
Phase 2 consumer: `notifications` writes a **staff dashboard feed** entry for a new client
order and for a client cancelling. Client emails per status: Phase 6.

## Jobs
None.

## Frontend changes needed
- Staff app: none expected (contract = pending types); move order/message types from
  `pending-types.ts` to generated ones; add `orders` to `NEXT_PUBLIC_REAL_AREAS`. "Dispatch" and
  "Delivered" show the backend's 422 until Phase 5.
- Portal (`web/`): **My orders** (list with status filter + unread badge), **New shipment**
  (service type, pickup, destination, requested date, goods lines, temperature range for cold
  chain, notes, contact prefilled), **order detail** (status timeline, price once confirmed,
  rejection reason, lines, edit + cancel while pending, message thread). Requires a verified
  email (banner). Header "Request a shipment" opens New shipment. Old SQLite portal code removed.

## Acceptance criteria
- [x] Verified client creates an order: `pending`, `client_portal`, contact prefilled, `ORD-<year>-0001` then `-0002`
- [x] Unverified client → 403 `email_not_verified`; deactivated client → 401
- [x] Client cannot set status / price / driver / internal fields (extra fields → 422)
- [x] Client lists, views, edits (pending only) and cancels (pending only) own orders
- [x] Client B gets 404 on view / edit / cancel of client A's order; A's orders never in B's list
- [x] `internal_notes` absent from every client response; price hidden until confirmed; driver hidden until dispatched
- [x] Cold chain without limits → 422; min ≥ max → 422; `other` clears limits
- [x] Staff create for an existing client (prefilled) and for a walk-in without account
- [x] Confirm requires collection date, driver name + phone, price (and limits for cold chain) → 422 `missing_fields` listing them
- [x] Reject needs a reason; client sees it. Client cannot cancel a confirmed order; staff can
- [x] Every other transition (incl. dispatch until Phase 5) → 422 with from / to / allowed
- [x] Dispatcher cannot change the price after confirmation (403); admin can; not after rejected/cancelled
- [x] Staff edits refused after dispatch except internal notes / price; dates in the past → 422
- [x] Concurrent creates never duplicate a reference; sequence restarts each year
- [x] Filters (status, service type, source, client, created and collection dates, has_unread, payment_status, q) and unread counts work
- [x] Accountant lists and views; 403 on create, edit, status
- [x] Client token → 401 on `/ops/orders`; staff token → 401 on `/client/orders`
- [x] `order.created` / `order.status_changed` published; staff feed entry on new client order and client cancel
- [x] Ops client list / detail show order counts, recent orders and totals

## Open questions
- Answered 2026-12-02: clients see "Kulmax" on staff messages; no backdating; old portal code removed.
- Phase 5: assign a truck (`vehicle_id`), dispatch, deliver, `vehicle_plate` for the client.
