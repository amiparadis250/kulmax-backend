# 0006. Separate staff and client auth, with client data isolation

Date: 2026-11-26 · Status: proposed

## Context
Until now only Kulmax staff used the API. Clients (individuals and businesses) now get accounts
on a separate Next.js client portal: they sign up, create shipment requests (orders), follow them
and message Kulmax. Staff keep the operations app. A mistake here would let a client see
another client's orders, or reach staff-only data (trucks, temperatures, sales).

## Decision
1. **Two audiences, two URL spaces.** Staff routes live under `/api/v1/ops/...`, client routes
   under `/api/v1/client/...`. Device ingest stays separate (`/api/v1/ingest/...`). `/health` is
   at the root.
2. **Audience-bound tokens.** Every access token carries `aud`: `staff` or `client`, plus
   `sub` = user id or client id. `get_current_user` (staff) only accepts `aud=staff`;
   `get_current_client` only accepts `aud=client`. A token for one audience is a 401 on the
   other's routes. Decoding always checks `aud`.
3. **Different token lifecycles.**
   - Staff: unchanged (stateless JWT access + refresh, ADR 0005).
   - Clients: short JWT access token (15 min) + **opaque refresh token stored hashed** in
     `client_refresh_tokens`, rotated on every refresh. Logout revokes it; password reset and
     deactivation revoke all of them; reuse of a revoked refresh token revokes the whole family.
     Single-use, hashed, expiring `client_action_tokens` handle email verification, email change
     and password reset.
4. **Data isolation.** Every `/client` route gets the client id from the token through one shared
   dependency (`CurrentClient`). Client-facing service/repository functions take `client_id` as a
   required argument and filter by it in the query itself (not after loading). A resource owned
   by another client returns **404**, never 403, so ids cannot be probed.
5. **Two routers per shared feature.** Features serving both audiences have `router_client.py`
   and `router_ops.py`, with separate response schemas (`...ClientOut` vs `...OpsOut`). Client
   schemas are written as allow-lists: internal fields (internal notes, staff ids) are simply not
   declared, so they cannot leak by accident.
6. **Abuse limits.** Public client endpoints (signup, login, forgot-password, resend
   verification) and client messages are rate-limited with a small DB-backed limiter
   (`core/rate_limit.py`), so limits hold across several API workers without Redis.

## Consequences
- Staff URLs change from `/api/v1/auth`, `/api/v1/users` to `/api/v1/ops/auth`, `/api/v1/ops/users`
  (nothing deployed yet, so no migration cost).
- Every new client route needs an isolation test (client B gets 404 on client A's data).
- Client refresh tokens add two small tables and a cleanup job for expired rows.
- Staff tokens issued before this change (no `aud`) stop working; acceptable pre-launch.
- Client access tokens stay valid up to 15 minutes after logout/deactivation (deactivation is
  also checked on every request, so a deactivated client is refused immediately).
