# Clients
Status: implemented (emails pending: events are published, `notifications` will send them; ops client view gets the orders summary with `orders`)

## Purpose
Accounts for Kulmax customers (individuals and businesses) who use the client portal to sign
up, create shipment requests (orders), follow them and message Kulmax. One login per client;
a business is a client with a company name. Staff can list, view and (admin)
deactivate clients. See ADR 0006.

## Data model
`clients`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| type | varchar(20) | `individual` \| `business` (CHECK) |
| full_name | varchar(255) | not null, trimmed; the person using the account |
| company_name | varchar(255) | required when `business`, must be null when `individual` (CHECK) |
| phone | varchar(30) | E.164, `^\+[1-9][0-9]{7,14}$` (spaces/dashes stripped; local `07…` → `+2507…`) |
| email | varchar(255) | unique, stored lower-cased; login name |
| password_hash | varchar(255) | argon2 (same as staff) |
| address | text | nullable |
| business_category | varchar(20) | nullable; `agriculture` \| `hospitality` \| `food_beverage` \| `retail` \| `other` (CHECK); business only |
| tin_number | varchar(9) | nullable; RRA TIN, 9 digits (spaces/dashes stripped); business only |
| transport_needed | varchar(20) | nullable; `refrigerated` \| `fresh_produce` \| `food_delivery` \| `parcel_delivery` \| `other` (CHECK); both types |
| email_verified_at | timestamptz | null until verified |
| is_active | bool | default true |
| last_login_at | timestamptz | nullable |
| created_at, updated_at | timestamptz | |

`client_refresh_tokens`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| client_id | uuid | fk clients, indexed |
| family_id | uuid | all rotations of one login share it |
| token_hash | varchar(64) | unique, SHA-256 of the opaque token |
| expires_at | timestamptz | login + 30 days |
| revoked_at | timestamptz | nullable |
| created_at, updated_at | timestamptz | |

`client_action_tokens`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| client_id | uuid | fk clients, indexed |
| purpose | varchar(20) | `verify_email` \| `reset_password` |
| token_hash | varchar(64) | unique, SHA-256 |
| new_email | varchar(255) | nullable; set for an email change |
| expires_at | timestamptz | verify: 48 h, reset: 1 h |
| used_at | timestamptz | nullable |
| created_at, updated_at | timestamptz | |

`rate_limit_events` (owned by `core/rate_limit.py`, shared plumbing): {id, key varchar(200),
created_at}, index (key, created_at). Rows older than 1 day are deleted by a worker job.

## Endpoints: client portal (`/api/v1/client`, tag `client-auth` / `client-profile`)
| method | path | auth | request | response | errors |
|---|---|---|---|---|---|
| POST | `/auth/signup` | public, rate-limited | {type, full_name, company_name?, phone, email, password (8–128), address?, business_category?, tin_number?, transport_needed?} | 202 `{message}` (same text whether or not the email exists) | 422, 429 |
| POST | `/auth/verify-email` | public | {token} | 200 `ClientMeOut` (email-change link) | 400 `invalid_token` |
| POST | `/auth/verify-email-code` | client (unverified ok), rate-limited | {code: 6 digits} | 200 `ClientMeOut` | 409 `already_verified`, 422 `invalid_code` / `code_expired`, 429 |
| POST | `/auth/resend-verification` | client, rate-limited | | 202 `{message}` | 409 `already_verified`, 429 |
| POST | `/auth/login` | public, rate-limited | {email, password} | `ClientTokenOut` {access_token, refresh_token, token_type, expires_in} | 401 `invalid_credentials`, 403 `account_deactivated`, 429 |
| POST | `/auth/refresh` | refresh token | {refresh_token} | `ClientTokenOut` (rotated) | 401 `invalid_token` |
| POST | `/auth/logout` | public (refresh token) | {refresh_token} | 204 | (always 204) |
| POST | `/auth/forgot-password` | public, rate-limited | {email} | 202 `{message}` (always identical) | 429 |
| POST | `/auth/reset-password` | public | {token, new_password} | 200 `{message}` | 400 `invalid_token`, 422 |
| GET | `/me` | client | | `ClientMeOut` | 401 |
| PATCH | `/me` | client | {type?, full_name?, company_name?, phone?, address?, business_category?, tin_number?, transport_needed?, new_password? + current_password} | `ClientMeOut` | 400 `wrong_password`, 422 |
| POST | `/me/change-email` | client | {new_email, current_password} | 202 `{message}` | 400 `wrong_password`, 422 |

`ClientMeOut`: id, type, full_name, company_name, phone, email, address, business_category,
tin_number, transport_needed, email_verified (bool),
created_at. Never password_hash, never token data.

## Endpoints: operations (`/api/v1/ops/clients`, tag `ops-clients`)
| method | path | roles | request | response | errors |
|---|---|---|---|---|---|
| GET | `/ops/clients` | all staff | page, limit, `q` (name, company, email, phone), `type`, `is_active`, `email_verified` | `Page[ClientOpsOut]` | |
| GET | `/ops/clients/{id}` | all staff | | `ClientDetailOpsOut` (profile + order counts by status + 20 most recent orders, via `orders.service`) | 404 |
| POST | `/ops/clients/{id}/deactivate` | admin | | `ClientOpsOut` | 403, 404, 409 `already_inactive` |
| POST | `/ops/clients/{id}/reactivate` | admin | | `ClientOpsOut` | 403, 404, 409 `already_active` |

Clients cannot reach any `/ops` route (client token → 401).

## Business rules
1. Email unique, case-insensitive. Signup with an existing email returns the same 202 as a
   new signup and emails the existing owner "you already have an account" (no enumeration).
2. A business client must have `company_name`; an individual must not. `business_category` and
   `tin_number` are business-only too (422 at signup, 422 `business_only_field` on PATCH);
   switching to `individual` clears all three. `transport_needed` is optional for both types
   (the portal form asks for it). Both types have exactly the same rights. *(Phase 1, owner
   decision 2026-12-02: the portal's signup fields were added to the backend.)*
3. Signup creates an unverified, active client and emails a **6-digit code** *(owner
   2026-12-08; was a link)*. The client signs in and types it on the portal
   (`POST /auth/verify-email-code`); the portal shows only that screen until then. Unverified
   clients can log in, read `/me`, verify, resend, change their email and log out; **every other
   client route** (orders, payments, messages, profile edits) → 403 `email_not_verified`
   (`get_verified_client` in `core/auth.py`).
   - The code: random, valid 15 min, stored as an HMAC (keyed with `JWT_SECRET`, bound to its
     row id), never in clear. Wrong → 422 `invalid_code`; none active → 422 `code_expired`;
     5 tries per 15 min per client → 429. Resend replaces the old code (3/hour).
   - Email change still uses a link to the new address (`/auth/verify-email`, rule 5).
4. Verification and reset tokens: 32 random bytes, URL-safe, stored as SHA-256, single use,
   expire (verify 48 h, reset 1 h). Issuing a new token of the same purpose invalidates older
   unused ones. Using one marks it used.
5. Email change: `new_email` must not belong to another client; the email changes only when the
   link sent to the new address is used; until then login uses the old email. A successful
   change sets `email_verified_at` to now.
6. Login: wrong password / unknown email → 401 `invalid_credentials` (identical). Correct
   password but deactivated → 403 `account_deactivated` (message: contact Kulmax).
7. Access token: JWT `aud=client`, `sub=client_id`, 15 min. Each request reloads the client;
   inactive → 401.
8. Refresh: opaque token (30 days), rotated on every use (old one revoked). Presenting an
   already-revoked token revokes every token in that family (theft detection) → 401.
9. Logout revokes the given refresh token; always 204 (even if unknown).
10. Forgot password always returns the same 202. If the email belongs to an active client, a
    reset link is emailed. Reset sets the new password, revokes all refresh tokens and marks
    the email verified (the link proved ownership).
11. Changing the password via PATCH requires `current_password`.
12. Deactivate: client can no longer log in or refresh; all refresh tokens revoked; existing
    orders are kept untouched. Reactivate restores login.
13. Rate limits (429 `rate_limited`, `Retry-After` header): signup 5/hour per IP; login 10 per
    15 min per IP+email; forgot-password 3/hour per email and 20/hour per IP;
    resend-verification 3/hour per client.
14. Client IP comes from the connection (behind the proxy: uvicorn `--proxy-headers` with the
    proxy as the only trusted forwarder).

15. *(Phase 1)* Email links point at the portal: `CLIENT_PORTAL_URL` (new setting, default
    `http://localhost:3001`) + `/verify-email?token=…` and `/reset-password?token=…`.
16. *(Phase 1)* Until `notifications` sends real email, a **development-only** handler
    (`APP_ENV=development`) subscribes to the three client events and prints the email
    (to, subject, link) to the API console, so verify / reset can be tested by hand. It is never
    registered in `test` or `production`, so rule "tokens are never logged" still holds there.

## What the frontend expects (Phase 0)
The client portal is `web/` (owner, 2026-12-02). Today it signs up, logs in and stores data in its
own SQLite store (`web/src/lib/db.server.ts`, `db-client.ts`). Its business-only signup collects
company, contact person, email, phone, business address, business category, TIN and "transport
needed"; there is no individual type, no verify page, no reset page and no profile page.

## Frontend changes needed (Phase 1, `web/`)
- New `web/src/integrations/` (same pattern as the staff app): `client.ts` (fetch wrapper for
  `${NEXT_PUBLIC_API_URL}/api/v1/client`, error body → message, one shared refresh on 401 then
  retry, logout on failure), `session.ts` (tokens + `ClientMeOut` in localStorage), `types/`
  generated from `/openapi.json` (`npm run api:types`). No new libraries
  (`openapi-typescript` via `npx`, as in the staff app).
- `/login`: login → `POST /auth/login` + `GET /me`; deactivated → show the 403 message.
- Signup: type switch **individual / business**; fields `full_name`, `company_name` (business
  only), `phone`, `email`, `password`, `address` (optional), `business_category` and
  `tin_number` (business only, optional), `transport_needed` (required by the form), privacy
  checkbox. Success signs the client in (the "verify your email" banner shows); if the email
  already had an account, it shows "check your email".
- New pages `/verify-email?token=` (calls verify, then shows success/expired with "resend"),
  `/reset-password?token=` (new password form). Forgot-password form calls the API.
- New **Profile** tab: view/edit `PATCH /me` (name, phone, address, type/company), change
  password (needs current password), change email (needs current password; "check your new inbox").
  Banner "Verify your email" with resend while `email_verified` is false.
- Logout calls `POST /auth/logout` with the refresh token, then clears the session.
- Portal guard (`portal-gate.tsx`) uses the new session.
- The SQLite-backed tabs (requests, parcels, history, addresses, notifications, management)
  cannot work with backend accounts. Phase 1 hides them; the portal shows Overview + My account
  only. Phase 2 brings orders on `/client/orders`. Owner decision 2026-12-02: the portal matches
  the backend (no parcels / tracking numbers, address book, portal notifications or in-portal
  admin area: the staff app is the admin side); `/tracking` redirects to `/portal`; the contact
  form goes to the backend (`inquiries.md`) and shows on the admin dashboard.
- Dev ports: staff app `:3000`, portal `:3001`; `CORS_ORIGINS` lists both.

## Service interface (for other features)
- `get_client(session, client_id)`; `get_active_client(...)` (used by `core.auth`)
- `get_order_profile(session, client_id) -> {contact_name, company_name, phone, email, verified}`
  (orders prefill + verified check)
- `get_contact(session, client_id) -> {email, full_name}` (notifications)

## Events published / consumed
Published (consumed by `notifications`):
- `client.verification_requested` {client_id, email, token, reason: `signup` | `email_change` | `resend`}
- `client.password_reset_requested` {client_id, email, token}
- `client.signup_existing_email` {email}
Tokens travel only in-process to build the email link; they are never logged.

## Jobs
- `cleanup_client_tokens`: daily, delete expired/used action tokens and refresh tokens expired
  more than 7 days ago; delete `rate_limit_events` older than 1 day.

## Acceptance criteria
- [x] Signup (individual and business) → 202, client stored unverified, verification email queued (fake sender)
- [x] Business without company_name → 422; individual with company_name → 422; bad phone → 422
- [x] Signup with an existing email → identical 202, no second account, "already have an account" email
- [x] Verify with valid token → verified; reused / expired / unknown token → 400 `invalid_token`
- [x] Login works before verification; returns access + refresh tokens; sets last_login_at
- [x] Wrong password and unknown email → identical 401; deactivated → 403 `account_deactivated`
- [x] Refresh rotates the token; the old token no longer works; reusing it revokes the family
- [x] Logout revokes the refresh token; always 204
- [x] Forgot password: identical 202 for known, unknown and deactivated emails; email only for active known client
- [x] Reset with valid token changes password, revokes all refresh tokens; token cannot be reused
- [x] PATCH /me updates fields; password change needs correct current_password
- [x] Email change: old email keeps working until the link is used; then new email logs in and is verified
- [x] Client token → 401 on every `/ops` route; staff token → 401 on every `/client` route (re-checked as new client routes are added)
- [x] Staff (all roles) list/search/filter clients and view one
- [x] Client list has orders_count / owed_rwf; detail has order counts, 20 recent orders and money totals (Phase 2; paid from Phase 3)
- [x] Deactivate/reactivate: admin only (staff → 403); deactivated client cannot log in or refresh
- [x] Rate limits return 429 with Retry-After after the limit
- [x] `/me` never returns password_hash or token data
- [x] *(Phase 1)* Signup and PATCH store business_category / tin_number / transport_needed; business-only fields refused for individuals and cleared on switching to individual
- [x] *(Phase 1)* Verification and reset emails link to `CLIENT_PORTAL_URL`; in development the link is printed to the console; in test/production nothing is printed
- [x] *(Phase 1)* Portal end to end on the real API: individual and business signup, verify link, login, reload stays signed in, silent refresh, profile edit, password change, email change, forgot + reset, logout revokes the refresh token, deactivated client sees the "contact Kulmax" message

## Open questions
- Should business clients later get several logins (team members under one company)?
- TIN on invoices / monthly billing for business clients?
- Should clients see a temperature log of their own delivered cold-chain shipment (proof of cold chain)?
- Record who deactivated a client and why (`deactivated_by`, `deactivation_reason`)?
- What happens to a deactivated client's pending orders (left as is, or auto-cancelled)? Draft: left as is.
- Client self-service account deletion (privacy)? Not built.
