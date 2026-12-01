# Orders
Status: draft

## Purpose
Shipment requests. Clients create them on the portal; staff handle them (confirm, assign
vehicle and driver, dispatch, deliver). Staff can also create an order for a client who calls or
walks in, with or without a client account. Order lines are free text; no inventory.
Orders are completely separate from sales.

## Data model
`orders`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| reference | varchar(20) | unique, auto `ORD-<year>-<seq, 4+ digits>`, e.g. `ORD-2026-0001` |
| client_id | uuid | fk clients, nullable (null only for staff orders for someone without an account), indexed |
| source | varchar(20) | `client_portal` \| `staff` |
| created_by_staff_id | uuid | fk users, nullable; set when source = staff |
| contact_name | varchar(255) | not null; prefilled from the client profile |
| company_name | varchar(255) | nullable; prefilled for business clients |
| contact_phone | varchar(30) | not null, E.164; prefilled |
| service_type | varchar(20) | `cold_chain` \| `other` |
| pickup_location | varchar(255) | not null |
| destination | varchar(255) | not null |
| requested_collection_date | date | nullable; what the client asks for |
| collection_date | date | nullable; set by staff, required to confirm |
| client_notes | text | nullable; written by the client (or staff on their behalf), visible to both |
| internal_notes | text | nullable; **staff only, never on `/client` routes** (was `notes`) |
| vehicle_id | uuid | fk vehicles, nullable until dispatch |
| driver_name | varchar(120) | nullable until dispatch |
| driver_phone | varchar(30) | nullable until dispatch, E.164 |
| status | varchar(20) | `pending` \| `confirmed` \| `dispatched` \| `delivered` \| `rejected` \| `cancelled` |
| rejection_reason | text | required when rejected; shown to the client |
| cancellation_reason | text | optional |
| confirmed_at, dispatched_at, delivered_at, rejected_at, cancelled_at | timestamptz | set on transition |
| created_at, updated_at | timestamptz | |

`order_lines`: id, order_id (fk, cascade delete), position int, description varchar(500) not
null, quantity varchar(100) not null (free text, e.g. "20 boxes"), timestamps.

`order_reference_counters`: {year int pk, last_value int}; row-locked (`SELECT ... FOR UPDATE`)
to issue references without duplicates under concurrency.

## Status flow
| from → to | who | requirements |
|---|---|---|
| pending → confirmed | staff (OPERATIONS) | `collection_date` set |
| pending → rejected | staff (OPERATIONS) | `rejection_reason` (1–1000 chars) |
| pending → cancelled | client (own order) or staff (OPERATIONS) | reason optional |
| confirmed → dispatched | staff (OPERATIONS) | `vehicle_id` (active vehicle), `driver_name`, `driver_phone` |
| confirmed → cancelled | staff only (OPERATIONS) | reason optional |
| dispatched → delivered | staff (OPERATIONS) | |
Any other transition, or a client attempting a staff-only one → 422 `invalid_status_transition`
with `details: {from, to, allowed}`. `delivered`, `rejected`, `cancelled` are final.

## Endpoints: client portal (`/api/v1/client/orders`, tag `client-orders`)
All require a client token; every query is filtered by the token's client id; another
client's order → 404.
| method | path | request | response | errors |
|---|---|---|---|---|
| POST | `/client/orders` | `OrderClientCreate` {service_type, pickup_location, destination, requested_collection_date?, client_notes?, contact_name?, company_name?, contact_phone?, lines ≥ 1} | 201 `OrderClientOut` | 403 `email_not_verified`, 422 |
| GET | `/client/orders` | page, limit, `status` (multi), `from`, `to` (created date, Kigali) | `Page[OrderClientListOut]` incl. `unread_messages` | |
| GET | `/client/orders/{id}` | | `OrderClientOut` | 404 |
| PATCH | `/client/orders/{id}` | same fields as create, all optional; `lines` replaces all | `OrderClientOut` | 404, 422 `order_not_editable` |
| POST | `/client/orders/{id}/cancel` | {reason?} | `OrderClientOut` | 404, 422 `invalid_status_transition` |

`OrderClientOut` declares only: id, reference, status, service_type, contact fields,
pickup_location, destination, requested_collection_date, collection_date, client_notes, lines,
rejection_reason, cancellation_reason, status timestamps, created_at, and — only when status is
`dispatched` or `delivered` — `vehicle_plate`, `driver_name`, `driver_phone` (null otherwise).
Never: internal_notes, created_by_staff_id, vehicle_id.

## Endpoints: operations (`/api/v1/ops/orders`, tag `ops-orders`)
Roles per ADR 0007/0009 (`core/roles.py`): ALL_ROLES = admin, staff, accountant; OPERATIONS = admin, staff; FINANCE = admin, accountant; MANAGERS = admin; ADMINS = admin.
GET routes: ALL_ROLES (the accountant reads orders). POST, PATCH and `/status`: OPERATIONS
(accountant → 403).
| method | path | request | response | errors |
|---|---|---|---|---|
| GET | `/ops/orders` | page, limit, `status` (multi), `service_type`, `source`, `client_id`, `vehicle_id`, `from`, `to`, `q` (reference, contact, company) | `Page[OrderOpsListOut]` incl. `unread_messages` (staff side) | |
| POST | `/ops/orders` | `OrderOpsCreate`: optional `client_id` (prefills contact fields), else contact fields required; + all client fields, `internal_notes?` | 201 `OrderOpsOut` | 404 client, 422 |
| GET | `/ops/orders/{id}` | | `OrderOpsOut` (everything, incl. internal_notes, client summary, vehicle plate) | 404 |
| PATCH | `/ops/orders/{id}` | any field incl. internal_notes, collection_date, vehicle_id, driver_* | `OrderOpsOut` | 422 `order_not_editable` |
| POST | `/ops/orders/{id}/status` | {status, reason?, collection_date?, vehicle_id?, driver_name?, driver_phone?} | `OrderOpsOut` | 422 `invalid_status_transition`, 422 `missing_fields` |

## Business rules
1. Clients must be logged in, active and **email-verified** to create orders. There are no
   public/anonymous order endpoints.
2. Client-created orders: `source = client_portal`, `client_id` from the token, contact fields
   default from the profile (the client may override them for this order).
3. Clients never set: status, vehicle, driver, collection_date, internal_notes, source, client_id.
   Unknown fields in client requests → 422 (schemas forbid extra fields).
4. Client edits and cancels only while `pending`. Staff edit while `pending` or `confirmed`
   (vehicle/driver can be assigned before dispatch); `internal_notes` editable in any status.
5. References are sequential per calendar year (Africa/Kigali), never reused.
6. `internal_notes` never appear in any `/client` response, event payload sent to clients, or
   client email.
7. Lines: at least one; max 50.

## Service interface
- `list_client_orders(session, client_id, ...)`, `get_client_order(session, client_id, order_id)`
  (404 if not owned) — used by `order_messages` for ownership checks
- `get_order_for_staff(...)`, `order_counts_for_client(...)`, `recent_orders_for_client(...)` (clients ops view)
- `is_thread_open(order)` → false when `cancelled` or `rejected`

## Events published / consumed
- `order.created` {order_id, reference, source, client_id} → notifications: staff dashboard
  feed entry + email to admins; email to the client when source = client_portal.
- `order.status_changed` {order_id, reference, client_id, old_status, new_status, actor_type
  (`client` | `staff`), actor_id, reason} → notifications: client email per status.
- Consumes none.

## Jobs
None.

## Acceptance criteria
- [ ] Verified client creates an order: `pending`, `client_portal`, contact prefilled from profile, reference `ORD-<year>-0001` then `-0002`
- [ ] Unverified client → 403 `email_not_verified`; deactivated client → 401
- [ ] Client cannot set status/vehicle/driver/internal fields (extra fields → 422)
- [ ] Client lists, views, edits (pending only) and cancels (pending only) **own** orders
- [ ] Client B gets 404 on view / edit / cancel of client A's order, and A's orders never appear in B's list
- [ ] `internal_notes` absent from every client response (create, list, view, edit, cancel)
- [ ] Vehicle plate and driver visible to the client only once dispatched
- [ ] Staff create order for an existing client (prefilled) and for a walk-in without account
- [ ] Every allowed transition works with the right actor; every other transition → 422 with from/to/allowed
- [ ] Confirm without collection_date → 422 `missing_fields`; dispatch without vehicle/driver → 422; reject without reason → 422
- [ ] Client cannot cancel a confirmed order; staff can
- [ ] Concurrent creates never duplicate a reference; sequence restarts each year
- [ ] `order.created` and `order.status_changed` published with old/new status and actor
- [ ] Staff list filters (client_id, source, status, ...) and unread counts work
- [ ] Client token → 401 on `/ops/orders`; staff token → 401 on `/client/orders`
- [ ] Accountant lists and views orders; 403 on create, edit and every status change

## Open questions
- Are orders editable by staff after dispatch (e.g. to fix a typo)? Draft: only internal_notes.
- Should the vehicle type have to match the service type (cold_chain order → cold_chain vehicle)?
- Price/quote on the order before confirmation? Not in scope (sales are separate).
- Should clients see a temperature log of their delivered cold-chain shipment?
