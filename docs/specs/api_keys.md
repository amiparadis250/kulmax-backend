# API keys
Status: implemented (Phase 5, 2026-12-05)

## Purpose
Let the hardware company's gateway post temperature readings to Kulmax
(`POST /api/v1/ingest/readings`). Owner decision 2026-12-05: Kulmax has **no sensor registry**;
the hardware provider pushes readings, one key per provider, and Kulmax matches each batch to a
truck by its plate (readings.md).

## Data model
`api_keys`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| name | varchar(80) | who holds it, e.g. "Hardware company" |
| mode | varchar(10) | `test` \| `live` (CHECK) |
| prefix | varchar(16) | first characters of the key (`kmx_live_ab12`), shown in lists |
| key_hash | varchar(64) | unique; SHA-256 of the key (the key itself is never stored) |
| created_by | uuid | fk users, nullable (null when made from the command line) |
| last_used_at | timestamptz | nullable |
| revoked_at | timestamptz | nullable; set = the key no longer works |
| created_at, updated_at | timestamptz | |

Key format: `kmx_<mode>_<32 random url-safe chars>`. High entropy, so a fast hash with an indexed
lookup is safe (same as refresh tokens).

## Endpoints (admin only)
| method | path | request | response | errors |
|---|---|---|---|---|
| GET | `/api/v1/ops/api-keys` | | `list[ApiKeyRead]` newest first | |
| POST | `/api/v1/ops/api-keys` | {name, mode} | 201 `ApiKeyCreated` = `ApiKeyRead` + `key` (shown once) | 422 |
| POST | `/api/v1/ops/api-keys/{id}/revoke` | | `ApiKeyRead` | 404 |

`ApiKeyRead` = {id, name, mode, prefix, created_at, last_used_at, revoked_at}.

## Command
`uv run python tasks.py create-api-key --name "Hardware company" --mode test` prints the key
once. For the first key, before the admin screen exists.

## Business rules
1. The key is shown once, at creation. Lost key → create a new one.
2. Ingest reads the `X-Api-Key` header; missing, unknown or revoked → 401 `invalid_api_key`.
3. `last_used_at` moves on every accepted request (at most once a minute is enough; not required).
4. **Test** keys run the whole ingest (validation, plate and order matching) and return the same
   result, but **store nothing** and raise no incidents (`stored: false` in the response), so the
   hardware team can test against real trucks without polluting history.
5. **Live** keys store readings and feed incident evaluation.
6. Rotation = create a new key, switch the gateway, revoke the old one. Several live keys may be
   active at once.

## Acceptance criteria
- [x] Create returns the key once; list never shows it
- [x] Ingest without key / wrong key / revoked key → 401
- [x] Test key: response reports matching, nothing stored
- [x] Live key: readings stored
- [x] Non-admin → 403 on every `/api-keys` route
