# Kulmax backend

FastAPI API for **Kulmax**, a transport company in Rwanda. Single business, no multi-tenancy.
Two audiences, each with its own Next.js app: **staff** (operations app) and **clients**
(individuals and businesses, client portal). Drivers have no accounts.

What it does: **orders** (shipment requests: clients create them on the portal, staff handle
them), **order messages** (client ↔ Kulmax thread per order), **clients** (portal accounts),
**sales** (money received: payments for orders or one-off sales), **finance** (money accounts,
expenses, payables, transfers, spending summary),
**inquiries** (website contact form),
**temperature monitoring** of ~10 cold-chain vehicles (the hardware provider's gateway pushes
readings with an API key; Kulmax matches them to trucks by plate and to orders by time), and
**incidents + alerts** (high / low / offline) via WhatsApp (self-hosted OpenWA), email and dashboard.

## Stack
Python 3.13 + uv · FastAPI · Pydantic v2 · pydantic-settings · PostgreSQL (16+) · SQLAlchemy 2.0
async + asyncpg · Alembic · PyJWT · pwdlib (argon2) · httpx · APScheduler 3 (separate worker
process) · pytest + pytest-asyncio · ruff · mypy (strict on `app/`).
All times stored in UTC (`timestamptz`); business timezone `Africa/Kigali` (`core/time.py`).

## Layout (feature-based vertical slices)
```
app/main.py            create_app(): CORS, error handlers, /health, mounts OPS_ROUTERS under
                       /api/v1/ops, CLIENT_ROUTERS under /api/v1/client, ingest under /api/v1/ingest
app/worker.py          APScheduler process; auto-loads every features/*/jobs.py `register()`
app/core/              plumbing only, no business rules:
  config  db (Base, EntityMixin, get_session)  security (hash, JWT with aud)  auth
  (get_current_user + require_roles for staff; get_current_client for clients)  roles  errors
  events  time  pagination  rate_limit
app/features/<name>/   models  schemas  repository  service  router_ops | router_client
                       [dependencies] [jobs] [templates] [cli]
migrations/            Alembic (async); env.py auto-imports every features/*/models.py
tests/                 conftest.py (fixtures) + features/<name>/test_*.py
docs/specs/<name>.md   one spec per feature: the source of truth for behaviour
docs/decisions/        ADRs
```
Reference features to copy: **`users`** (CRUD, rules, CLI) and **`auth`** (no tables, uses
another feature's service).

## Two audiences (ADR 0006)
| | staff | clients |
|---|---|---|
| URL prefix | `/api/v1/ops/...` | `/api/v1/client/...` |
| token | JWT `aud=staff`, stateless refresh | JWT `aud=client` (15 min) + stored, rotated refresh token |
| dependency | `require_roles(...)` → `CurrentUser` | `get_current_client` → `CurrentClient` |
| router file | `router_ops.py` | `router_client.py` |
| schemas | `...OpsOut` | `...ClientOut` (allow-list: internal fields are never declared) |
Gateway ingest is `/api/v1/ingest/...` (`X-Api-Key`, api_keys.md). A token of one audience is 401
on the other.

**Client data isolation (non-negotiable):** every `/client` route takes the client id only from
`CurrentClient`, passes it to the service, and the repository filters by it **in the query**.
Another client's resource → **404** (never 403). Every client route has a test proving client B
cannot read or change client A's data. Client request schemas forbid extra fields.

## Feature rules
- A feature owns its tables. Other features **never** import its `repository.py`/`models.py` or
  query its tables. They call its `service.py` or subscribe to its events (`core/events.py`).
  Database foreign keys to another feature's table are fine (integrity); joins/queries are not.
- `repository.py` = queries only. `service.py` = business rules + transaction (services call
  `await session.commit()` on writes). Routers are thin: validate, check role, call service,
  return a schema. A feature serving one audience has one router (`router_ops.py` or
  `router_client.py`); a feature serving both has both, each exporting `router`.
- Every ops route declares roles: `Depends(require_roles(*ALL_ROLES | OPERATIONS | FINANCE |
  MANAGERS | ADMINS))` (`core/roles.py`). Three roles (ADR 0009): `admin` (runs the business;
  `MANAGERS` = admin), `staff` (= dispatcher), `accountant`. Permission table: ADR 0007 as
  amended by 0009 (no manager or owner role).
  Every client route depends on `get_current_client`. Public routes (login, signup, refresh, forgot/reset password, health, gateway ingest) have a comment saying why.
  Permissions are enforced here, never only in the frontend.
- Email is sent only by `notifications`, reacting to events. Other features publish events
  (after commit) and never call an email/WhatsApp API. Clients get email only, never WhatsApp.
- Models inherit `EntityMixin, Base` (UUID pk, `created_at`, `updated_at`). Enums are stored as
  strings with a CHECK constraint (`Enum(..., native_enum=False, create_constraint=True)`).
- Business errors raise `AppError` subclasses from `core/errors.py` with a specific `code`
  (`NotFoundError`, `ConflictError`, `BusinessRuleError`, `PermissionDeniedError`, ...).
- Jobs live in the worker, never in the API process. Run exactly one worker.
- Don't add features, tables or libraries that aren't in a spec without asking. If code and
  spec disagree: stop, ask, update the spec first, then the code.

## API conventions
- Prefix `/api/v1/ops` or `/api/v1/client`, plural nouns (`/orders`, `/orders/{id}/status`).
  Tags: `ops-<feature>` / `client-<feature>` so the two frontends can generate separate clients.
- Every route has `response_model`; routers pass `responses=ERROR_RESPONSES` (OpenAPI is used to
  generate the frontend's TypeScript types, keep it clean).
- Errors: `{"error": {"code": "...", "message": "...", "details": {...}}}`. Request validation
  → 422 `validation_error`; business rule → 422 with a specific code; 401/403/404/409 as usual.
- Lists: `params: PageParams = Depends(page_params)` (`page` ≥1, `limit` 1–100, default 20) and
  return `Page[T]` = `{items, total, page, limit}`; filters are query params.
- PATCH bodies: only fields sent are changed (`model_dump(exclude_unset=True)`).
- Public client endpoints that could be abused are rate-limited (`core/rate_limit.py`) → 429
  `rate_limited` with `Retry-After`. Forgot-password and signup never reveal whether an email exists.
- `GET /health` (no auth) checks the DB.

## Commands (Windows-friendly; no make)
```
uv sync                                   # install
cp .env.example .env                      # then edit DATABASE_URL, TEST_DATABASE_URL, JWT_SECRET
uv run python tasks.py createdb           # create the dev database if missing
uv run python tasks.py migrate            # alembic upgrade head
uv run python tasks.py makemigration "add vehicles"   # autogenerate; always review the file
uv run python tasks.py seed-admin --email admin@kulmax.rw --full-name "Admin"
uv run python tasks.py seed-demo          # dev only: admin/staff/accountant@demo.kulmax.rw + 2 clients (SEED_DEMO_PASSWORD)
uv run python tasks.py create-api-key --name "Hardware company" --mode test   # gateway key, shown once
uv run python tasks.py seed-sample        # sample staff, clients, trucks, orders, sales, readings (@sample.kulmax.rw; --confirm-production on the server)
uv run python tasks.py dev                # API on :8000, docs at /docs (or: python run.py)
uv run python tasks.py worker             # scheduled jobs
uv run python tasks.py test               # pytest (wipes + migrates TEST_DATABASE_URL, must end _test)
uv run python tasks.py lint               # ruff check + format check + mypy
uv run python tasks.py format
```
Dev ports: staff app `:3000`, website + client portal (`web/`) `:3001`; both in `CORS_ORIGINS`.
With `APP_ENV=development` the API prints client emails (verify / reset links to
`CLIENT_PORTAL_URL`) to its console (`notifications/dev_email.py`); tests force `APP_ENV=test`.

Event handlers run after the publisher's commit and open their own session with
`core.db.handler_session()`; tests point it at the test transaction (`override_handler_session`).

Tests: real Postgres; each test runs in a rolled-back transaction. Fixtures: `client` (HTTP),
`session`, `make_user(role, ...)`, `admin`/`staff`/`accountant`, `auth_headers(user)` (staff).
Client-portal fixtures in `tests/features/clients/conftest.py`: `make_client(...)`,
`client_headers(c)`, `login_client(...)`, `published` (captures events).

## How to add a feature
1. Read `docs/specs/<feature>.md` (+ specs it depends on). Resolve open questions first.
2. Models in `models.py` → `tasks.py makemigration` → review and edit the migration.
3. `repository.py` (queries) → `service.py` (rules, commits, events) → `schemas.py` →
   `router_ops.py` / `router_client.py` (register in `OPS_ROUTERS` / `CLIENT_ROUTERS` in `main.py`).
4. Jobs in `jobs.py` with `register(scheduler)`; event handlers imported in the feature `__init__`.
5. Tests in `tests/features/<feature>/` covering every acceptance criterion and every role.
6. `tasks.py lint` and `tasks.py test` pass.
7. Spec → `Status: implemented`, tick criteria. Update the feature list below.

## Features
| Feature | Status |
|---|---|
| auth, users | implemented (`/ops`, `aud=staff`) |
| clients | implemented (verify / reset emails sent by `notifications`; dev prints them, see Commands) |
| inquiries | implemented (website contact form → admin dashboard) |
| orders, order_messages | implemented without dispatch/delivery (Phase 2); Phase 5 adds them |
| sales | implemented, linked to orders, correctable (Phase 3) |
| vehicles | truck list with capacity (no limits: they live on orders) |
| notifications | bell feed, staff WhatsApp alerts via OpenWA + reminders + log (Phase 6a); client email via SMTP (Titan): verify / reset + order (payment) emails |
| api_keys | implemented (Phase 5: one key per hardware provider; `tasks.py create-api-key`) |
| readings, incidents, tracking | implemented; Phase 5: no sensors (plate → truck, time → order, No data job) |
| sensors | retired 2026-12-05 (no sensor registry) |
| finance | implemented: money accounts (code, funds add/withdraw, statement), expenses (paid now) and payables (paid later, payments), transfers, summary (money out, no profit), receipts (≤ 3 MB); `sales.account_id`. No invoices |
| reports | implemented (JSON; CSV built in the app) |
| dashboard | spec draft, skeleton only |

Build order (integration brief, docs/integration/): 1 auth + clients + inquiries (done) → 2 orders + order_messages (done, no dispatch) → 3 sales linked to orders + truck list (done) →
4 sensors, readings, incidents → 5 dispatch + delivery → 6 notifications, dashboard, reports, settings.

## Deployment
One VPS (Debian, Docker Compose): Caddy (HTTPS) → `web` (kulmaxapp.tech), `staff` (app.kulmaxapp.tech),
`api` (api.kulmaxapp.tech); `worker` and `db` (Postgres 16) internal only. Files and runbook in
`deploy/` (`docker-compose.prod.yml`, `Caddyfile`, `.env.example`, `deploy.sh`, `backup.sh`,
`DEPLOY.md`; local test: `docker-compose.local.yml`). In production the API refuses to start
with a default `DATABASE_URL`, a weak `JWT_SECRET` or non-https `CORS_ORIGINS`, and `/docs` is
off unless `EXPOSE_DOCS=true`. Migrations run from `deploy.sh`, not on container start.

## Deferred (decided to postpone)
- Staff incident emails. Dev/tests use the fake email sender (`EMAIL_BACKEND=fake`; dev prints
  client emails to the API console). WhatsApp: `WHATSAPP_BACKEND=fake` in dev/tests;
  OpenWA runs as the `openwa` container (deploy/DEPLOY.md "WhatsApp alerts").
