# 01. Auth (staff + clients), client signup fields, website inquiries

Date: 2026-12-02 · Phase 1 of the integration brief · Status: done, **not committed** (the owner commits).

## Decisions taken in this phase (owner, 2026-12-02)
- 3 staff roles stay (ADR 0009); temperature limits stay on the order; the client portal is `web/`.
- The portal follows the backend: no parcels / tracking numbers, address book, portal
  notifications or in-portal admin area (the staff app is the admin side). `/tracking` → `/portal`.
- The portal's signup fields (business category, TIN, transport needed) are added to the backend.
- The website contact form goes to the backend and shows on the **admin dashboard**.
- Tokens stay in localStorage for now; WhatsApp / staff alert settings wait for Phase 6.

## Backend (`backend/`)
| Change | Where |
|---|---|
| Staff login rate limit: 10 per 15 min per IP + email → 429 `rate_limited` | `features/auth/service.py`, `router_ops.py` |
| Clients: `business_category`, `tin_number` (9 digits), `transport_needed`; business-only rule; cleared when switching to individual | `features/clients/{models,schemas,service}.py`, migration `0007` |
| New feature **inquiries**: public `POST /client/inquiries` (5/hour/IP), admin `GET /ops/inquiries`, `POST /ops/inquiries/{id}/handle`, `/reopen`; event `inquiry.received` | `features/inquiries/`, migration `0008`, `docs/specs/inquiries.md` |
| `users.service.names_by_ids` (for "handled by" names) | `features/users/` |
| `tasks.py seed-demo` (dev only): `admin@`, `staff@`, `accountant@demo.kulmax.rw` + `client@` (individual) and `business@demo.kulmax.rw`, all verified, password `SEED_DEMO_PASSWORD` | `features/users/cli.py`, `clients.service.seed_demo_client` |
| Settings `CLIENT_PORTAL_URL` (default `http://localhost:3001`), `SEED_DEMO_PASSWORD`; CORS default adds `:3001` | `core/config.py`, `.env.example` |
| Dev email printer: in `APP_ENV=development` the API prints verify / reset / "already have an account" emails with their portal links | `features/notifications/dev_email.py`, `main.py` |
| Tests force `APP_ENV=test` (the printer never runs in tests) | `tests/conftest.py` |

## Staff app (`Kulmax-frontend/`)
- **Hybrid mode:** `NEXT_PUBLIC_REAL_AREAS=users,clients,inquiries` sends those areas (and `auth`)
  to FastAPI and keeps everything else on the mock. A mocked call made with a real token acts as
  the mock account with the same role (`mockTokenForRole`). The role switcher signs in with the
  `NEXT_PUBLIC_DEMO_*` accounts whenever sign-in is real, and its badge reads "hybrid API"
  (`src/lib/env.ts`, `src/integrations/client.ts`).
- **Admin dashboard → "Website inquiries"** panel (DataTable with search, filters, paging; a row
  opens every field with email / call buttons; Mark handled / Reopen). Permission `inquiries.view` = admin.
  Mock routes and seed data too.
- Client detail shows business category, TIN and transport needed.
- Types regenerated (`src/integrations/types/schema.d.ts`). `.env.example` updated.

## Portal (`web/`)
- New `src/integrations/` (`client.ts`, `session.ts`, `auth.ts`, `labels.ts`, generated `types/`);
  `npm run api:types`. No new libraries.
- `/login`: sign in, sign up (Business / Individual, the 3 extra fields), forgot password, all
  against `/api/v1/client`. Backend messages shown (wrong password, deactivated, 429, field errors).
- New pages `/verify-email?token=` and `/reset-password?token=`.
- Portal: **Overview** + **My account** (details, change password, change email), the
  "confirm your email" banner with "Send the link again", sign out revokes the refresh token.
  The SQLite tabs are hidden until Phase 2 (orders).
- Contact form → `POST /client/inquiries`.
- Dev server on **:3001** (`npm run dev`).

## Checks run
- Backend: `tasks.py lint` (ruff, format, mypy strict): clean. `tasks.py test`: **140 passed**
  (was 112). Migrations 0007 + 0008 applied to the dev DB; `seed-demo` ran.
- Staff app: typecheck clean, lint clean, **80 tests passed**, `next build` (hybrid env) OK.
- Portal: typecheck clean, `next build` OK.
- End to end against the running API (32/32 passed):
  - staff login + `/me` for all 3 roles, refresh, wrong role → 403, login rate limit → 429
  - client business signup with the new fields, login before verifying, verify link from the dev console (and not reusable)
  - client token → 401 on `/ops`, staff token → 401 on `/client`
  - client refresh rotation (old token refused), profile edit, password change, forgot + reset via the printed link, logout revokes the refresh token
  - dispatcher sees the client but can't deactivate; admin deactivates → client login 403 `account_deactivated`
  - contact form → admin list (empty phone → null) → handled with the admin's name; dispatcher → 403
  - CORS preflight allowed from `:3000` and `:3001`
- **Not done:** clicking through the screens in a browser (no browser here). Please try the
  steps below once.

## Try it
```
# backend
uv run python tasks.py migrate && uv run python tasks.py seed-demo && uv run python tasks.py dev
# staff app (.env.local)
NEXT_PUBLIC_REAL_AREAS=users,clients,inquiries
NEXT_PUBLIC_DEMO_ADMIN_EMAIL=admin@demo.kulmax.rw  (+ STAFF / ACCOUNTANT, password = SEED_DEMO_PASSWORD)
npm run dev                      # :3000
# portal
npm run dev                      # web/, :3001 — sign up; the verify link appears in the API console
```

## Left / pending
- Unused old portal code still in `web/`: SQLite store (`lib/db.server.ts`, `lib/db-client.ts`,
  `app/api/db/*`, `hooks/use-records.ts`) and components `portal/{shipping-form, requests-list,
  parcels-list, addresses, notifications, management, manage-parcels}`, `tracking/*`. To delete
  in Phase 2 once "My orders" replaces them (or now, on request).
- Header button "Request a shipment" opens the portal Overview until Phase 2.
- Admin email on new inquiries: Phase 6 (`inquiry.received` is already published).
- httpOnly cookies instead of localStorage: deferred.
- Staff `receive_whatsapp_alerts` / E.164 staff phones: Phase 6.
