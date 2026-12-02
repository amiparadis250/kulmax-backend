# 02. Orders (without dispatching), message threads, staff notification bell

Date: 2026-12-02 · Phase 2 of the integration brief · Status: done, **not committed** (the owner commits).

## Decisions (owner, 2026-12-02)
- Frontend naming wins: `pickup_location`, `destination`, `requested_collection_date`,
  `client_notes`, goods as `lines[]`, order-level `min_temp_c` / `max_temp_c`; no `temperature_class`.
- **Confirm** needs collection date, driver name + phone, agreed price (and limits for cold chain).
  The dispatcher sets the price at Confirm; only the admin changes it afterwards.
- Clients see "Kulmax" on staff messages. No past dates for anyone. Old SQLite portal code and its
  database removed (the database held only the auto-created portal admin).

## Backend
| Change | Where |
|---|---|
| `orders`: models (orders, order_lines, order_reference_counters), client + ops routes, status flow pending → confirmed / rejected / cancelled, confirmed → cancelled; dispatch / deliver refused until Phase 5 | `features/orders/`, migration `0009` |
| Order payment fields already returned (`amount_paid_rwf` 0, `balance_rwf` = price, `payment_status` unpaid) so Phase 3 changes no shape | `orders/service.py` `payment_of` |
| `GET /ops/orders/{id}/payments`: empty page until Phase 3 | `orders/router_ops.py` |
| `order_messages`: thread per order, unread counts both sides, `has_unread` filter, read-only when rejected/cancelled, no walk-in messages, 10/min client rate limit | `features/order_messages/` |
| `notifications` (Phase 2 slice): `notifications` table, staff bell `GET /ops/notifications/feed`, `POST …/feed/{id}/read`; entries for client new order, client cancel, client message; reading a thread clears its message entries | `features/notifications/` |
| Clients (ops): list adds `orders_count`, `owed_rwf`; detail adds `order_counts`, `recent_orders`, `totals` | `clients/router_ops.py`, `orders.service.client_order_stats` |
| `core/phone.py` (shared E.164 normalising), `core.time.business_today()` | `core/` |
| `core.db.handler_session()` for event handlers + `override_handler_session` for tests; one test no longer clears every event handler | `core/db.py`, `tests/conftest.py`, `tests/test_app.py` |

## Staff app (`Kulmax-frontend/`)
- Order, message, feed and client-extra types now come from the generated `schema.d.ts`
  (`pending-types.ts` keeps only filters and the Phase 5 `vehicle_id` as `PendingDispatchFields`).
  No screen changes were needed: the contract is the shape the screens already used.
- Hybrid areas can name a sub-path: `NEXT_PUBLIC_REAL_AREAS=users,clients,inquiries,orders,notifications/feed`.

## Portal (`web/`)
- **My orders** (status filter, paging, unread badge, price once confirmed), **order detail**
  (progress steps, rejection / cancellation note, route, collection date, temperature, price,
  goods, edit + cancel while pending, message thread that marks Kulmax's messages read),
  **New shipment** (cold chain / other, pickup, destination, preferred date, temperature range,
  goods lines, notes, contact for this shipment), **Overview** (counts, recent orders).
  New shipment needs a confirmed email. Links `?tab=request` / `?tab=requests` still work.
- Header / footer "Request a shipment" → `?tab=new`; home page strip → "Follow my orders".
- Removed: SQLite store (`lib/db.server.ts`, `lib/db-client.ts`, `lib/api.server.ts`,
  `app/api/db/*`), `hooks/use-records.ts`, old portal / tracking components, `data/` database.
  New small `hooks/use-api-data.ts` (no new library).

## Checks run
- Backend: lint + mypy clean; **193 tests pass** (140 before), incl. a real two-connection race
  for order references.
- Staff app: typecheck, lint clean; 80 tests pass; `next build` with orders real: OK.
- Portal: typecheck clean; `next build` OK.
- End to end against the running API: **30/30** Phase 2 checks:
  - portal create (prefilled contact, hidden internal fields), staff view, bell entry
  - another client → 404 on order and thread
  - message both ways with unread counts and mark-read; accountant can't post; client sees "Kulmax"
  - confirm without details → `missing_fields`; confirm with price; client sees price, not driver
  - client can't cancel a confirmed order; dispatcher can't change price, admin can
  - dispatch refused (Phase 5); accountant can't change status
  - client edit; rejection reason visible; closed thread read-only; client cancel + bell entry
  - walk-in order; client list / detail extras; payment filter; client token refused on /ops
  - Phase 1 checks re-run: 32/32.
- **Not done:** clicking through the screens in a browser.

## Try it
```
backend:   uv run python tasks.py migrate && uv run python tasks.py dev
staff app: NEXT_PUBLIC_REAL_AREAS=users,clients,inquiries,orders,notifications/feed  → npm run dev (:3000)
portal:    npm run dev (:3001), sign in as business@demo.kulmax.rw (SEED_DEMO_PASSWORD)
```
Dev data: the E2E run left a few demo orders (ORD-2026-0001…) on the demo accounts.

## Left / pending
- Phase 3: payments from linked sales (`payment_of`, `/payments`, client totals' `paid_rwf`).
- Phase 4–5: `vehicle_id` FK, truck / driver on the client view after dispatch, dispatch + deliver.
- Phase 6: client emails per status and for staff messages; the staff dashboard (`/ops/dashboard`)
  still runs on the mock (its "new orders" widgets show mock orders in hybrid mode).
- Your `web/.env` still has the old `ADMIN_EMAIL` / `ADMIN_PASSWORD` lines; they are unused now.
- Deletions in `web/` are staged with `git rm` (not committed).
