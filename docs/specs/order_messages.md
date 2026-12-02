# Order messages
Status: implemented (Phase 2, 2026-12-02); client email for staff messages: Phase 6

## Purpose
One message thread per order between the client and Kulmax staff: the written record of what
was agreed. Messages cannot be edited or deleted. Staff internal notes stay in
`orders.internal_notes` and never go in the thread.

## Data model
`order_messages`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| order_id | uuid | fk orders, indexed with created_at |
| sender_type | varchar(10) | `client` \| `staff` (CHECK) |
| sender_client_id | uuid | fk clients; set iff sender_type = client (CHECK) |
| sender_staff_id | uuid | fk users; set iff sender_type = staff (CHECK) |
| body | text | 1–2000 chars after trimming |
| read_by_client_at | timestamptz | nullable; meaningful for staff messages |
| read_by_staff_at | timestamptz | nullable; meaningful for client messages |
| created_at, updated_at | timestamptz | (updated only by read markers; body never changes) |

## Endpoints
Client (`/api/v1/client/orders/{order_id}/messages`, tag `client-orders`), client token, own
orders only (another client's order → 404):
| method | path | request | response | errors |
|---|---|---|---|---|
| GET | `.../messages` | page, limit (oldest first) | `Page[MessageClientOut]` | 404 |
| POST | `.../messages` | {body} | 201 `MessageClientOut` | 404, 422 `thread_closed`, 429 |
| POST | `.../messages/read` | | 204 (marks all staff messages read by client) | 404 |

Staff (`/api/v1/ops/orders/{order_id}/messages`, tag `ops-orders`): GET for ALL_ROLES;
POST and `/read` for OPERATIONS (the accountant reads threads but cannot post or mark read → 403).
Roles per ADR 0007/0009 (`core/roles.py`): ALL_ROLES = admin, staff, accountant; OPERATIONS = admin, staff; FINANCE = admin, accountant; MANAGERS = admin; ADMINS = admin.
| method | path | request | response | errors |
|---|---|---|---|---|
| GET | `.../messages` | page, limit | `Page[MessageOpsOut]` | 404 |
| POST | `.../messages` | {body} | 201 `MessageOpsOut` | 404, 422 `thread_closed`, 422 `no_client_account` |
| POST | `.../messages/read` | | 204 (marks all client messages read by staff) | 404 |

`MessageClientOut`: id, sender_type, sender_name ("Kulmax" for every staff message; the
client's own name for theirs), body, created_at, read (staff message: read by the client;
client message: read by staff).
`MessageOpsOut` (exact staff-app shape): id, order_id, sender_type, sender_name (client name or
the staff member's full name), sender_staff_id, sender_client_id, body, read_by_client_at,
read_by_staff_at, created_at.

## Business rules
1. One thread per order; no separate thread table.
2. No edit or delete endpoints exist.
3. When the order is `cancelled` or `rejected`, the thread is read-only: POST → 422
   `thread_closed`; GET and read markers still work.
4. Staff can only post on orders that have a `client_id` (walk-in orders without an account
   have nobody to read the thread) → 422 `no_client_account`.
5. Unread counts per order: client side = staff messages with `read_by_client_at` null; staff
   side = client messages with `read_by_staff_at` null. Shown in client and staff order lists
   (`unread_messages`). Any staff member marking read marks it read for all staff.
6. Rate limit: max 10 messages per minute per client → 429 `rate_limited`.
7. Body is stored as plain text (frontend escapes it); trimmed; empty after trim → 422.

## Service interface
- `unread_counts(session, order_ids, side: "client" | "staff") -> dict[order_id, int]`
  (called by the orders routers to fill `unread_messages`; imported inside the function to
  avoid an import cycle, since order_messages depends on orders.service for ownership/status)

## Events published / consumed
- Publishes `order_message.created` {message_id, order_id, reference, client_id, sender_type}
  → notifications: client message → staff dashboard feed (Phase 2; no WhatsApp, no email);
  staff message → email to the client ("You have a new message about ORD-…"): Phase 6.
  Staff marking a thread read also marks its feed entries read.
- Consumes none.

## Jobs
None.

## Acceptance criteria
- [x] Client posts and reads messages on own order; staff posts and reads on any order
- [x] Client B gets 404 on list / post / read of client A's thread
- [x] Body empty or > 2000 chars → 422
- [x] No edit/delete routes exist (405/404)
- [x] Accountant reads a thread; posting or marking read → 403
- [x] Rejected or cancelled order: POST → 422 `thread_closed` for both sides; GET still works
- [x] Staff post on an order without client → 422 `no_client_account`
- [x] Unread counts correct on both sides in order lists; mark-read resets the right side only
- [x] 11th client message within a minute → 429
- [x] `order_message.created` published; client message → staff dashboard notification (client email: Phase 6)

## Open questions
- Clients see "Kulmax" for staff messages (default; see chat).
- Attachments (photos of goods, delivery notes)? Not built.
- The thread stays open after `delivered` (for claims).
