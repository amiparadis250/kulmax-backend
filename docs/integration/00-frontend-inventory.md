# 00. Frontend inventory (Phase 0)

Date: 2026-12-02 · Read-only review, no code changed.

Repos reviewed:
- `Kulmax-frontend/`: **staff operations app** (Next.js 16, React 19, TanStack Query 5, react-hook-form + zod, shadcn/ui, recharts).
- `web/`: public website + **client portal** (Next.js 16, shadcn/ui). It has its own SQLite database and API (`/api/db/...`, a PocketBase-style record store). It does not talk to this backend.
- `backend/`: this repo. `auth`, `users`, `clients` are implemented; every other feature is a draft spec + skeleton.

---

## 1. Screens

Status compares each screen with the target screen list in the integration brief (section 4).

### Staff app (`Kulmax-frontend`, routes `/workspace/<section>`, demo copies under `/preview/<section>`)

| Route | Shows / does | Status |
|---|---|---|
| `/login` | Email + password; dev role switcher (demo account per role) | done |
| `/workspace/dashboard` | Per role. **Dispatcher**: new orders waiting, "To dispatch" table (with payment badge). **Accountant**: "Delivered, not paid" table, "To collect" KPI. **Admin**: business dashboard (Today/Week/Month/Year vs previous period; sales, operations, reports), "Needs your attention" (incidents to resolve, system health, quick links), team panel | done (to-do lists are per role, not merged for multi-permission users) |
| `/workspace/orders` | Server-paged table, filters (status, service type, source, payment status, unread, dates), search; row ⋯ menu: confirm, reject, dispatch, delivered, record payment, view | done |
| `/workspace/orders/new` | Staff creates an order: client picker (cmdk) or walk-in contact fields, service type, pickup, destination, requested date, goods lines, client notes, internal notes, client's temperature range (cold chain) | done |
| `/workspace/orders/[id]` | Detail: status actions, goods lines, contact, internal notes, **message thread**, **Payment card** (price, paid, balance, payments list, "Record payment"), **Temperature card** (live reading vs order limits, trip chart, incidents) | done (no map, no pins) |
| `/workspace/fleet` | Trucks table (status On the road / Available / Parked, carried order, latest reading, sensor online) + "On the road" (dispatched orders); admin add/edit truck, link sensor; park / put in service | partly (no map, no GPS) |
| — truck detail | Removed on purpose (2026-11-30 decision: judging temperature happens on the order) | missing (by decision) |
| `/workspace/incidents` | Incidents list, acknowledge, resolve with note | partly (no incident detail page with chart / map) |
| `/workspace/sales` | Sales table with filters + total, record sale dialog (can link to an order) | partly (no edit, no refund kind) |
| "To collect" list | Accountant dashboard table "Delivered, not paid" | partly (dashboard widget, not its own page) |
| `/workspace/clients`, `/clients/[id]` | Clients list (orders count, owed), detail (contact, money totals, orders table), admin deactivate | done |
| `/workspace/reports` | Orders, sales, incidents, temperatures, offline periods; CSV export | done (UI) |
| `/workspace/settings` | Tabs: users (admin CRUD), sensors (register, token shown once, rotate), notifications (settings, WhatsApp status, log) | done (no "system health" tab; health sits on admin dashboard) |
| Notifications bell | Dashboard feed, mark read | done |
| Profile | User card in sidebar (name, role, last sign-in, sign out); no edit page | missing |
| `/workspace/deliveries`, `/on-the-road`, `/trucks` | Redirects into Fleet | — |

### Client portal (`web/`, routes `/login`, `/portal?tab=...`, `/tracking`)

| Route / tab | Shows / does | Status |
|---|---|---|
| `/login` (signup mode) | Business-only signup: company, contact person, email, phone, business address, business category, TIN, transport needed, password | partly (no individual type; different fields) |
| verify email | — | missing |
| `/login` (login mode) | Email + password | done (against SQLite) |
| forgot / reset password | Forgot form only; no reset page that takes a token | partly |
| `?tab=request` | "Shipping request" form (fields below) | partly (different model) |
| `?tab=requests` | My requests list | partly (no detail page, no edit, no cancel) |
| `?tab=parcels`, `?tab=history`, `/tracking` | Parcels with tracking numbers and delivery events (a separate concept from orders) | not in brief |
| `?tab=addresses` | Saved address book | not in brief |
| `?tab=notifications` | Portal notifications | not in brief (brief: client gets email only) |
| `?tab=management` (portal admin) | Admin inside the portal: change request status, create parcels and delivery events, list customers, inquiries, send notifications | not in brief (belongs in the staff app) |
| order detail + message thread | — | missing |
| profile | — | missing |

---

## 2. Data the frontends expect

Staff app types: `src/integrations/types/` (`schema.d.ts` generated from this backend's OpenAPI for auth/users/clients; `pending-types.ts` hand-written for everything else). Numbers (money, °C) are expected as **JSON numbers**, not decimal strings.

### Staff user (`MeRead`, `UserRead`): implemented
`id, email, full_name, phone, role ('admin' | 'staff' | 'accountant'), last_login_at` (+ `is_active`, `receive_whatsapp_alerts` on `UserRead`). UI labels `staff` as "Dispatcher".

### Client
- Staff app (`ClientOpsOut`, implemented): `id, type ('individual'|'business'), full_name, company_name, phone, email, address, email_verified, is_active, last_login_at, created_at`.
  - PENDING list extras: `orders_count, owed_rwf`.
  - PENDING detail extras: `order_counts, recent_orders, totals {ordered_rwf, paid_rwf, owed_rwf, open_rwf}`.
- Portal (SQLite `users`): `email, name, role ('customer'|'admin'), company, phone, business_address, business_category, tin_number, transport_needed, external_customer_id`.

### Order
**Staff app** (`OrderOpsListOut` / `OrderOpsOut`):

| Group | Fields |
|---|---|
| Identity | `id, reference, status (pending/confirmed/dispatched/delivered/rejected/cancelled), source, service_type ('cold_chain'|'other'), client_id` |
| Contact | `contact_name, company_name, contact_phone` |
| Route and goods | `pickup_location, destination, requested_collection_date, collection_date, goods_summary`; detail adds `lines[{id, position, description, quantity (free text)}]`, `client_notes, internal_notes` |
| Truck and driver | `vehicle_id, vehicle_plate, driver_name, driver_phone` |
| Temperature | `min_temp_c, max_temp_c` (the order's own limits) |
| Messages | `unread_messages` |
| Money | `agreed_price_rwf, amount_paid_rwf, balance_rwf, payment_status (unpaid/partly_paid/paid/overpaid)` |
| Lifecycle | `delivered_at, created_at, updated_at`; detail adds `rejection_reason, cancellation_reason, confirmed_at, dispatched_at, rejected_at, cancelled_at, created_by_staff_id, client {id, type, full_name, company_name, email, phone}` |

- Create (`OrderOpsCreate`): `client_id?` | contact fields, `service_type, pickup_location, destination, requested_collection_date?, client_notes?, internal_notes?, lines[{description, quantity}], min_temp_c?, max_temp_c?`.
- Status change (`OrderStatusChange`): `{status, reason?, collection_date?, vehicle_id?, driver_name?, driver_phone?, min_temp_c?, max_temp_c?, agreed_price_rwf?}`.
  - **Confirm** requires `collection_date`, `driver_name`, `driver_phone` and `agreed_price_rwf`, plus `min/max` for cold chain.
  - **Dispatch** requires `vehicle_id`.

**Portal** (SQLite `shipping_requests`): `company, contact_phone, goods (text), quantity (number ≥1), temperature (text), collection_address, collection_country, collection_district, collection_gps (text), delivery_address, delivery_country, delivery_district, delivery_gps, collection_date (text), notes, status ('Submitted'|'Under review'|'Confirmed'|'Completed'|'Cancelled'), external_order_id`.

### Message (`MessageOpsOut`, staff app only)
`id, order_id, sender_type ('client'|'staff'), sender_name, sender_staff_id, sender_client_id, body, read_by_client_at, read_by_staff_at, created_at`. Portal: none.

### Sale (`SaleRead`)
`id, sale_date, origin, destination, vehicle_id?, vehicle_plate, order_id?, order_reference, amount, currency 'RWF', payment_method (cash/mobile_money/bank_transfer/cheque/other), payment_reference, note, recorded_by, recorded_by_name, created_at`. List returns `total_amount`. Create: same minus server fields; `vehicle_id` required unless `order_id` given. No `kind` (payment/refund), no edit.

### Truck (`VehicleRead`)
`id, plate (normalised 'RAE451B', shown 'RAE 451 B'), type, in_service, is_active, created_at, updated_at`. **No temperature limits** (they moved to the order).

### Sensor (`SensorRead`)
`id, device_id, vehicle_id, offline_after_minutes, last_seen_at, is_active, online, token_rotated_at`; `SensorCreated` adds `device_token` (shown once). Offline periods: `id, sensor_id, vehicle_id, started_at, detected_at, ended_at, duration_seconds`.

### Reading
`ReadingRead {id, sensor_id, vehicle_id, temperature_c, measured_at, received_at}`; `LatestReadingRead {vehicle_id, plate, sensor_id, temperature_c, measured_at}`. **No humidity, door, cooling, battery, power, signal.**

### Position / GPS
**None anywhere.** No lat/lng fields, no map, no Google Maps library.

### Incident (`IncidentRead` / `IncidentDetail`)
`id, sensor_id, vehicle_id, vehicle_plate, order_id, order_reference, type (high/low/offline), status (open/acknowledged/resolved), opened_at, acknowledged_by(_name), acknowledged_at, resolved_by(_name), resolved_at, resolution_note, peak_temperature_c, limit_min_c, limit_max_c, offline_period_id`. Detail adds `readings[]` and `reminders[{sent_at, channel, recipient, status}]`. No position.

### Notification
- Feed: `DashboardNotificationRead {id, kind, template, subject, message, order_id, incident_id, read_at, created_at}`.
- Log: `NotificationLogRead` (channel whatsapp/email/dashboard, status queued/sent/failed, attempts, error, ...).
- Settings: `{reminder_interval_minutes, max_whatsapp_reminders, whatsapp_enabled, email_enabled}`.
- WhatsApp status: `{connected, checked_at}`.
- Portal notifications (SQLite): `owner, title, message, read`.

### Dashboard (`DashboardRead`)
- `orders_by_status, new_client_orders, recent_sales, sales_today_total`.
- `vehicles[VehicleTile {vehicle_id, plate, in_service, order_id, order_reference, min_temp_c, max_temp_c, temperature_c, measured_at, state, has_active_incident}]`.
- `active_incidents, generated_at`.

---

## 3. API calls

### Staff app
One client: `src/integrations/client.ts` (`api.get/post/...`), used through `useApi` / `useApiMutation` (`src/integrations/use-api.ts`) and feature hooks (`src/features/*/hooks/`). `NEXT_PUBLIC_API_MODE=mock` (default) routes every call to the in-process mock `src/integrations/mock/server.ts`. `real` calls `${NEXT_PUBLIC_API_URL}/api/v1`.

| Area | Calls (all `/api/v1/ops`) | Backend |
|---|---|---|
| auth | `POST /auth/login`, `POST /auth/refresh`, `GET /auth/me` | implemented |
| users | `GET/POST /users`, `GET/PATCH /users/:id` | implemented |
| clients | `GET /clients`, `GET /clients/:id`, `POST /clients/:id/deactivate`, `POST /clients/:id/reactivate` | implemented (list/detail extras pending) |
| orders | `GET/POST /orders`, `GET/PATCH /orders/:id`, `POST /orders/:id/status`, `GET /orders/:id/payments` | mock only |
| messages | `GET/POST /orders/:id/messages`, `POST /orders/:id/messages/read` | mock only |
| vehicles | `GET/POST /vehicles`, `GET/PATCH /vehicles/:id`, `PUT /vehicles/:id/in-service` | mock only |
| sensors | `GET/POST /sensors`, `GET/PATCH /sensors/:id`, `POST /sensors/:id/rotate-token`, `GET /sensors/:id/offline-periods` | mock only |
| readings | `GET /readings`, `GET /readings/latest` | mock only |
| incidents | `GET /incidents`, `GET /incidents/active`, `GET /incidents/:id`, `POST /incidents/:id/acknowledge`, `POST /incidents/:id/resolve` | mock only |
| sales | `GET/POST /sales`, `GET /sales/:id` | mock only |
| dashboard | `GET /dashboard` | mock only |
| notifications | `GET /notifications/feed`, `POST /notifications/feed/:id/read`, `GET /notifications/log`, `GET/PUT /notifications/settings`, `GET /notifications/whatsapp/status` | mock only |
| reports | `GET /reports/orders`, `/sales`, `/incidents`, `/temperatures`, `/offline-periods` | mock only |

Preview mode (`/preview/...`) uses a second, older layer (`src/integrations/records.ts`, localStorage collections). It never calls the backend.

### Portal (`web/`)
`src/lib/db-client.ts` → its own Next route handlers `/api/db/collections/<name>/records`, `/auth-with-password`, `/auth-refresh` and SSE `/api/db/events`. Collections: `users, shipping_requests, parcels, delivery_events, addresses, notifications, inquiries` (contact form). **No calls to this backend.**

---

## 4. Auth flow today

### Staff app
1. `POST /ops/auth/login` → `GET /ops/auth/me` with the new access token.
2. `{access_token, refresh_token, user}` is saved in **localStorage** (`kulmax:session`).
3. Each request sends `Authorization: Bearer`.
4. On 401 `token_expired`, one shared `POST /ops/auth/refresh` runs and the request is retried. A second 401 clears the session.
5. Logout only clears localStorage (staff refresh tokens are stateless JWTs, 7 days, not revocable).
6. Guard (`app/(app)/[mode]/workspace-gate.tsx`, client-side):
   - signed out → `/login?next=…`
   - role without the section permission → "No access" panel
7. Sidebar hides sections with `can()` from `src/lib/permissions.ts` (one file).
8. Dev role switcher signs in as the demo account per role (mock accounts, or seeded ones from `NEXT_PUBLIC_DEMO_*` env vars).

### Portal
Its own SQLite auth. The token is saved in localStorage (`db-client.ts`) and refreshed via `/auth-refresh`. Roles `customer` / `admin`. The guard is client-side (`portal-gate.tsx`).

**Safety note:** both apps keep long-lived refresh tokens in localStorage (staff 7 days, clients 30 days with the backend's client auth). Any XSS could steal them. See question Q8.

---

## 5. Gaps and conflicts with the brief

### A. Decisions already made that differ from the brief
| # | Brief says | Current state (decided by the owner, recorded in ADRs / frontend) |
|---|---|---|
| A1 | Roles `admin, manager, dispatcher, accountant` | ADR 0009 (2026-12-01): **3 roles** `admin, staff` (UI "Dispatcher"), `accountant`. Manager decisions → admin. Migration 0006 already applied. |
| A2 | Truck has `min/max_temp_c` + limit audit; alerts check truck limits | 2026-11-30 scope cut: **limits belong to the order**. Trucks have no limits; readings are checked against the carried order's limits; incidents carry `order_id`. Limit history removed. |
| A3 | Truck + driver assigned in phase 5 (dispatch) | Frontend: **driver name/phone + collection date required at Confirm**; truck required at Dispatch. |
| A4 | Price set by manager/admin at confirm | Frontend: **dispatcher enters `agreed_price_rwf` at Confirm**; only admin changes it afterwards. |
| A5 | Truck detail page (chart, route map, limit history) | Removed on purpose. Temperature is judged on the **order** page (Temperature card). |
| A6 | Sales spec: "never linked to orders" | Frontend already links sales to orders (several per order, payment status). The brief agrees; **`sales.md` must be rewritten**. |
| A7 | Ingest at `POST /api/v1/devices/readings` | `readings.md` / ADR 0006: `POST /api/v1/ingest/readings`. |
| A8 | `GET /api/v1/ops/me` | Implemented and used: `GET /api/v1/ops/auth/me`. Keep (frontend wins on naming). |
| A9 | Commit after each phase | Standing rule: **no commits unless the owner asks at that moment**. |
| A10 | Docker Compose in scaffold | Docker deferred until notifications / deployment. |

### B. Order field naming (frontend vs brief)
Following "naming → frontend wins", the contract would keep the **left** column:

| Frontend / `orders.md` | Brief |
|---|---|
| `pickup_location` | `collection_address` |
| `destination` | `delivery_address` |
| `requested_collection_date` | `preferred_collection_date` |
| `client_notes` | `additional_requirements` |
| `lines[{description, quantity}]` (1–50 free-text lines) | `goods_description` + `number_of_parcels` (>0) |
| `min_temp_c`, `max_temp_c` | `required_min_temp_c`, `required_max_temp_c` |
| — | `temperature_class` (chilled/frozen/ambient) |
| `collection_date` (staff-set, at confirm) | — |
| `goods_summary` (list) | — |
| sale `amount` | `amount_rwf` |
| payment methods include `cheque` | no `cheque` |
| — | sale `kind` (payment/refund), sale edit, "refund needed", credit warning |

### C. Missing in the staff app (brief wants)
- GPS everywhere: positions, live map, heading, route history, pins, "Arrived".
- Reading extras: humidity, door, cooling, battery, power source, signal, firmware.
- Incident detail page (chart, map, timeline).
- Refunds, sale edit, "refund needed" flag, credit warning at confirm.
- Merged to-do lists for users with several permissions; profile page; Google Maps.

### D. Client portal (`web/`) vs brief
The portal is a different product:
- business-only signup with extra fields (category, TIN, transport needed)
- "shipping requests" with country/district/GPS-text addresses, free-text temperature, a single quantity, and text statuses
- a separate **parcels + tracking numbers + delivery events** model
- an address book and in-portal notifications
- an **admin area inside the portal**

It has no individual accounts, email verification, reset-with-token, order detail, edit/cancel, message thread or profile. Its data lives in SQLite. Connecting it means rebuilding most portal screens on `/api/v1/client`.

---

## 6. Proposed integration approach

1. **Types:** keep the current setup:
   - `npm run api:types` regenerates `Kulmax-frontend/src/integrations/types/schema.d.ts` from `/openapi.json`.
   - When an area ships, move its types from `pending-types.ts` to the generated ones (`types/index.ts` re-exports).
   - Backend schemas expose money/°C as JSON numbers, which the frontend expects (needs a decision for sales; see Q10).
   - The portal gets the same script and an `integrations/` folder of its own.
2. **Mock switch per area:** today `NEXT_PUBLIC_API_MODE` is all-or-nothing.
   - Proposal: a small per-path switch in `integrations/client.ts`, e.g. `NEXT_PUBLIC_REAL_AREAS=auth,users,clients,orders`. Paths of listed areas go to FastAPI; the rest stay on the mock.
   - Auth must be real whenever any area is real (tokens must come from the backend).
   - Mock mode with an empty list keeps working.
3. **Demo users:** a `seed-demo` task creating one user per role, matching `NEXT_PUBLIC_DEMO_*` for the role switcher.
4. **Order of work:** auth → orders → sales → trucks → dispatch → rest, as in the brief. Each area gets its spec updated to the agreed contract first.

---

## Open questions (summary; asked in chat)
- Q1 Roles: 3 (ADR 0009) or back to 4?
- Q2 Temperature limits: order (current) or truck (brief)?
- Q3 Driver + collection date at Confirm (current) or at Dispatch (brief)?
- Q4 Price set by dispatcher at Confirm (current) or admin/manager only?
- Q5 Order goods: lines (current) or description + number of parcels? Add `temperature_class`?
- Q6 Client portal: rebuild in `web/` on the backend? Keep or drop parcels/tracking, address book, portal notifications, portal admin area, business-only signup fields?
- Q7 Commits per phase: allowed for this work?
- Q8 Token storage: keep localStorage or move to httpOnly cookies?
- Q9 Ingest path `/ingest/readings` or `/devices/readings`?
- Q10 Sales: `amount` vs `amount_rwf`, `cheque`, numbers vs decimal strings.
- Q11 Truck detail page and incident detail page: bring back?
