# Incidents
Status: Phase 5 in progress (2026-12-05)

## Phase 5b: time-based rules (owner "go with defaults", 2026-12-05); overrides what follows
Evaluated per new reading that carries a **cold-chain order** on a **monitored** truck (oldest
first). Each rule needs the condition to hold **continuously**, reading after reading on the same
trip, for its time; one reading the other way (or a reading without the value) breaks the streak.

| Type | Condition | Default | Peak |
|---|---|---|---|
| `high` | temperature > order max | 3 min | highest |
| `low` | temperature < order min | 3 min | lowest |
| `door_open` (new) | `door_open = true` | 5 min | — |
| `cooling_off` (new) | `cooling_on = false` | 2 min | — |
| `offline` (No data) | worker job, unchanged | 5 min; 10 min after dispatch | — |

- The streak starts at its first reading (`first_reading_id`); `opened_at` = the reading that
  completes the time. Limits are required only for high / low.
- Still bad while unresolved: the open incident takes the reading (`latest_reading_id`, peak).
- **Recovered:** a reading back to normal sets `recovered_at` on that type's unresolved incident
  and publishes `incident.recovered` (WhatsApp "back in range" in Phase 6). Bad again before
  anyone resolves it: `recovered_at` is cleared. A person still resolves every incident.
- **Delivery:** when the order becomes `delivered`, its unresolved `offline` (No data) incident is
  resolved automatically (note "Closed automatically: the order was delivered"; no user). Other
  types stay for a person.
- **Settings** (`incident_settings`, one row, admin): `out_of_range_minutes` 3,
  `no_data_minutes` 5, `first_data_minutes` 10, `door_open_minutes` 5, `cooling_off_minutes` 2;
  each 1–120. `GET` / `PUT /api/v1/ops/incidents/settings` (admin; PUT sends only what changes).
- Events: `incident.recovered` {incident_id, type, vehicle_id, order_id}.

## Phase 5 contract (2026-12-05): no sensors; overrides everything below where they differ
- Incidents are keyed by **truck and order**: `sensor_id` and `offline_period_id` are dropped.
  At most one unresolved incident per (truck, type): partial unique index on
  `(vehicle_id, type) WHERE status <> 'resolved'`.
- High / low: evaluated only for readings that carry an `order_id` of a cold-chain order with
  limits, on a monitored truck. Blip filter unchanged for now: the reading and the truck's
  previous reading out of limit in the same direction. (Time-based thresholds and settings:
  next slice.)
- **No data** (type stays `offline` in the API; the app shows "No data"): a worker job every
  60 s checks each **dispatched cold-chain** order on a monitored truck. It opens a `offline`
  incident when the truck's newest reading since dispatch is older than **5 minutes**, or when
  nothing has arrived **10 minutes** after dispatch. One event per run (`grouped: true`).
- New column `recovered_at` (timestamptz, nullable): set when data arrives again (offline) after
  the incident opened. The incident still needs a person to resolve it.
- Delivery closes nothing automatically yet (next slice: auto-resolve open no-data incidents).
- `IncidentRead` drops `sensor_id` and `offline_period_id`, adds `recovered_at`.
- Events: `incidents.opened` items drop `sensor_id`. Consumes `reading.recorded` only (the
  sensors' offline event is gone).

## Phase 4 contract (2026-12-02), pending "go": overrides the sections below where they differ
- **Limits come from the order the truck is carrying** (owner decision 2026-11-30): the
  `dispatched` order whose `vehicle_id` is this truck. No carried cold-chain order → no
  high/low evaluation (an empty truck can be any temperature). Offline incidents do not need an order.
- Incident gains `order_id` (fk orders, nullable), `lat`, `lng` (truck's last position when it
  opened). `IncidentRead` = frontend shape (`vehicle_plate`, `order_id`, `order_reference`,
  `acknowledged_by_name`, `resolved_by_name`, `limit_min_c`, `limit_max_c`, …) + `lat`, `lng`.
- Blip filter: 2 consecutive out-of-limit readings (same direction). One unresolved incident per
  sensor and type. Stays open until a person resolves it (resolve needs a note; acknowledge first).
- Acknowledge: admin, dispatcher. Resolve: admin. Accountant: no access (as now).
- `GET /ops/incidents` filters add `order_id` (the order page's Temperature card uses it).
- `IncidentDetail` = incident + readings around it (2 h before → 1 h after) + `positions` on that
  stretch + `reminders` (empty until Phase 6).
- Door and cooling: **shown, no alerts** (candidate alerts are Phase 6 questions).

## Purpose
Open, track and close temperature problems: `high`, `low` and `offline`. Decides *when* an
incident exists; `notifications` decides who hears about it.

## Data model
`incidents`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| sensor_id | uuid | fk sensors |
| vehicle_id | uuid | snapshot at opening |
| type | varchar(10) | `high` \| `low` \| `offline` |
| status | varchar(15) | `open` \| `acknowledged` \| `resolved` |
| opened_at | timestamptz | |
| acknowledged_by | uuid | fk users, nullable |
| acknowledged_at | timestamptz | nullable |
| resolved_by | uuid | fk users, nullable |
| resolved_at | timestamptz | nullable |
| resolution_note | text | required when resolved |
| first_reading_id | uuid | fk readings, nullable (null for offline) |
| latest_reading_id | uuid | fk readings, nullable |
| peak_temperature_c | numeric(5,2) | nullable; highest (high) / lowest (low) seen |
| offline_period_id | uuid | fk sensor_offline_periods, nullable |
| limit_min_c, limit_max_c | numeric(5,2) | limits in force when opened |
| created_at, updated_at | timestamptz | |
Partial unique index `(sensor_id, type) WHERE status <> 'resolved'` → at most one unresolved
incident per sensor and type.

## Endpoints
| method | path | roles | request | response | errors |
|---|---|---|---|---|---|
| GET | `/api/v1/ops/incidents` | admin, staff | page, limit, `status` (multi), `type`, `vehicle_id`, `from`, `to` | `Page[IncidentRead]` newest first | |
| GET | `/api/v1/ops/incidents/active` | admin, staff | | `list[IncidentRead]` (open + acknowledged) | |
| GET | `/api/v1/ops/incidents/{id}` | admin, staff | | `IncidentDetail` (incl. user names, readings) | 404 |
| POST | `/api/v1/ops/incidents/{id}/acknowledge` | admin, staff | | `IncidentRead` | 404, 422 `invalid_status_transition` |
| POST | `/api/v1/ops/incidents/{id}/resolve` | admin | {resolution_note (1–2000 chars, required)} | `IncidentRead` | 403, 404, 422 |

## Business rules
Evaluation applies only to sensors on **active, cold_chain, in_service** vehicles.
1. **High**: reading > vehicle `max_temp_c`. **Low**: reading < `min_temp_c`. Equal to a limit is OK.
2. **Blip filter**: open a high/low incident only when this reading AND the previous reading of
   the same sensor (by `measured_at`) are both out of limit in the same direction.
3. **No duplicates**: if an unresolved incident exists for (sensor, type), a further bad reading
   attaches to it (`latest_reading_id`, `peak_temperature_c` updated); no new incident.
4. **Offline**: on `sensors.offline_detected`, open one `offline` incident per listed sensor
   (unless an unresolved offline incident exists for it), linked to its offline period.
5. **Lifecycle**: `open → acknowledged → resolved`. Any other transition → 422
   `invalid_status_transition`. Resolving requires a non-empty note.
6. Return to normal (or back online) does **not** close the incident: it stays open until a
   person resolves it. The vehicle tile shows "normal" based on the latest reading.
7. Only admin can resolve; admin and staff can acknowledge. The accountant has
   no access to incidents (ADR 0007).
8. Uses vehicle limits at evaluation time and stores them on the incident.

## Events published / consumed
- Consumes `reading.recorded` (high/low evaluation), `sensors.offline_detected` (offline).
- Publishes `incidents.opened` {items: [{incident_id, type, vehicle_id, sensor_id}], grouped: bool}
  (one event per offline check run; one per high/low incident).
- Publishes `incident.acknowledged` {incident_id, by} (stops reminders), `incident.resolved`.

## Jobs
None (reminders belong to `notifications`).

## Acceptance criteria
- [ ] One reading above max → no incident; two consecutive above max → one `high` incident
- [ ] Above-max then below-min → no incident (different directions)
- [ ] Out, normal, out → no incident (not consecutive)
- [ ] Two consecutive below min → `low` incident
- [ ] Further bad readings attach to the open incident; no second incident for same sensor+type
- [ ] A `high` and a `low` incident can coexist for the same sensor
- [ ] After resolve, two new bad readings open a new incident
- [ ] Readings back to normal leave the incident open
- [ ] No incidents for vehicles that are inactive, not in service, or not cold-chain
- [ ] Offline event opens one offline incident per sensor; repeat event does not duplicate
- [ ] Acknowledge: open → acknowledged (admin, staff); twice → 422; accountant → 403 on every incident route; staff → 403 on resolve (ADR 0009)
- [ ] Resolve without note → 422; staff → 403; resolve from acknowledged works
- [ ] open → resolved directly → 422 (per lifecycle; see open question)
- [ ] Late (out-of-order) readings use measured_at order for the blip filter

## Open questions
- May an admin resolve directly from `open` (skip acknowledge)? Draft: no.
- Should offline incidents auto-resolve when the sensor comes back? Draft: no (same as temperature).
- Late buffered readings arriving hours later: still open incidents for past excursions, or only
  record them? Draft: open, with `opened_at` = now and readings showing the real time.
