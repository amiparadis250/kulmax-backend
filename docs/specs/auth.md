# Auth
Status: implemented

## Purpose
Email + password login for employees, token refresh, and `/me`. Owns no tables; reads users
through `users.service`. See ADR 0005 (stateless JWTs).

## Data model
None. Tokens are HS256 JWTs: `sub` (user id), `aud` = `staff`, `type` (`access` | `refresh`), `iat`, `exp`, `jti`.
Client accounts use a separate login under `/api/v1/client/auth` (see clients.md, ADR 0006).
Access token lifetime `ACCESS_TOKEN_MINUTES` (30), refresh `REFRESH_TOKEN_DAYS` (7).

## Endpoints
| method | path | roles | request | response | errors |
|---|---|---|---|---|---|
| POST | `/api/v1/ops/auth/login` | public | {email, password} | `TokenResponse` {access_token, refresh_token, token_type: "bearer", expires_in} | 401 `invalid_credentials` |
| POST | `/api/v1/ops/auth/refresh` | public (refresh token) | {refresh_token} | `TokenResponse` (new pair) | 401 `invalid_token`, `token_expired` |
| GET | `/api/v1/ops/auth/me` | all roles | Bearer access token | `MeRead` {id, email, full_name, phone, role, last_login_at} | 401 |

Clients send `Authorization: Bearer <access_token>` on every other route.

## Business rules
1. Wrong password, unknown email and inactive account all return the same 401
   `invalid_credentials` (no account enumeration; unknown emails still cost a hash check).
2. Login is case-insensitive on email and records `last_login_at`.
3. Access tokens are rejected on `/refresh`; refresh tokens are rejected as access tokens.
4. Every token use reloads the user: inactive or deleted user → 401.
5. Expired token → 401 `token_expired`; malformed / bad signature → 401 `invalid_token`.
6. 401 responses carry `WWW-Authenticate: Bearer`.
7. Tokens without `aud=staff` (e.g. client tokens) are rejected on every staff route (401).
8. In production the API refuses to start if `JWT_SECRET` is the default or shorter than 32 chars.

9. *(Phase 1)* Login is rate-limited like the client login: 10
   attempts per 15 min per IP + email → 429 `rate_limited` with `Retry-After`
   (`core/rate_limit.py`). Successful logins count too (simple, same as clients).
10. There is no staff logout endpoint: refresh tokens are stateless (ADR 0005), so logout =
    the app forgets its tokens. A deactivated user is refused on the next request (rule 4).

## What the frontend expects (Phase 0)
The staff app (`Kulmax-frontend/src/integrations/client.ts`, `features/auth/hooks/use-auth.ts`)
already calls `POST /ops/auth/login`, `POST /ops/auth/refresh` (once, shared, on 401
`token_expired`, then retries) and `GET /ops/auth/me`, and keeps `{access_token, refresh_token,
user}` in localStorage (`kulmax:session`; owner decision 2026-12-02: keep localStorage for now).
Permissions are derived from `role` in `src/lib/permissions.ts`; `MeRead` needs no
`permissions` list. The dev role switcher signs in with `NEXT_PUBLIC_DEMO_{ADMIN,STAFF,ACCOUNTANT}_*`.

## Commands
- `tasks.py seed-admin --email ... --full-name ...` (exists).
- *(Phase 1)* `tasks.py seed-demo`: development only (refuses when `APP_ENV=production`).
  Creates or updates one active user per role (`admin@demo.kulmax.rw`, `staff@...`,
  `accountant@...`) and one verified individual client and one verified business client
  (`client@demo.kulmax.rw`, `business@demo.kulmax.rw`), all with `SEED_DEMO_PASSWORD`.
  Idempotent (re-running resets their password and re-activates them).

## Frontend changes needed (Phase 1)
- Per-area switch: `NEXT_PUBLIC_REAL_AREAS` (comma list, e.g. `auth,users,clients`). Paths of
  listed areas go to FastAPI; others stay on the in-app mock. When any area is real, auth is
  real, and the mock accepts the real session (it trusts the signed-in user's role instead of
  its own tokens). `NEXT_PUBLIC_API_MODE=mock` with no areas = today's behaviour.
- Login form shows the 429 message from the backend.

## Events published / consumed
None.

## Jobs
None.

## Acceptance criteria
- [x] Valid login returns both tokens, `expires_in` = access lifetime, sets `last_login_at`
- [x] Login email is case-insensitive
- [x] Wrong password / unknown email / inactive user → identical 401 `invalid_credentials`
- [x] `/me` works for admin, staff and accountant
- [x] `/me` without token → 401 with `WWW-Authenticate: Bearer`
- [x] Refresh token used as access token → 401 `invalid_token`
- [x] Expired access token → 401 `token_expired`; garbage / wrong-secret token → 401 `invalid_token`
- [x] Refresh returns a working new access token
- [x] Access token used as refresh token → 401
- [x] Refresh for a deactivated user → 401
- [x] Staff routes moved to `/api/v1/ops/auth/*` (ADR 0006); old unprefixed paths → 404
- [x] Tokens carry `aud=staff`; a client token or a token without `aud` → 401 on staff routes
- [x] *(Phase 1)* 11th login attempt in 15 min for the same IP + email → 429 `rate_limited` with `Retry-After`
- [x] *(Phase 1)* `seed-demo` creates the 3 staff users and 2 verified clients; re-running changes nothing else; refused in production
- [x] *(Phase 1)* Staff app in real mode: login, reload stays signed in, expired access token refreshes silently, logout, role switcher, "No access" for a section the role lacks

## Open questions
- Login rate limiting: agreed in Phase 1 (rule 9). Account lockout: not planned.
- Revocable refresh tokens (token table with rotation)? Deferred, see ADR 0005.
- httpOnly cookies instead of localStorage: deferred (owner, 2026-12-02).
