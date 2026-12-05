# Readings
Status: Phase 5 in progress (2026-12-05)

## Phase 5 contract (2026-12-05): no sensors; overrides everything below where they differ
Owner decision 2026-12-05: Kulmax has **no sensor registry**. The hardware company's gateway
pushes readings (every 30–60 s, while a refrigerated order is on the road) in the `kulmax_v1`
format above. Kulmax matches them to a **truck by plate** and to the **order on board by time**.

**Ingest** `POST /api/v1/ingest/readings`
- Auth: header `X-Api-Key` (api_keys.md). Missing / unknown / revoked → 401 `invalid_api_key`.
  The per-sensor `X-Device-Token` and the body `device_token` are gone.
- `vehicle_plate` is **required** (normalised like vehicles: spaces/dashes ignored, upper-case).
  `device_id` is stored on each reading for tracing only.
- **Truck match:** the active truck with that plate. None → the batch is logged in
  `ingest_unmatched` (plate, device_id, reading count, first/last measured_at, received_at) and
  the response says `unmatched_plate: true`; nothing else is stored. (Re-attaching those readings
  once the truck is added: later, open question.)
- **Order match, per reading:** the truck's cold-chain or other order whose trip covers
  `measured_at` (`dispatched_at ≤ measured_at` and (`delivered_at` is null or
  `measured_at < delivered_at`)); latest dispatch wins. None → `order_id` null (stored for the
  truck's history; no incident evaluation).
- Duplicates: same truck + `measured_at` → ignored and counted (gateway retries are safe).
- Readings more than 5 min in the future → `rejected`. Batch ≤ 500, processed oldest first.
- Positions (`location`) go to tracking, keyed by truck.
- **Test key:** everything above runs, nothing is stored, no events (`stored: false`).
- Response `IngestResult` {accepted, duplicates, rejected[], positions, unmatched_plate, stored,
  vehicle_id, orders: [order ids matched]}.
- Live key, after commit: `reading.recorded` per new reading, oldest first, now carrying
  `vehicle_id` and `order_id` (no `sensor_id`).

**Data model changes:** `readings` drops `sensor_id`, gains `order_id` (fk orders, nullable,
indexed) and `device_id` (varchar(64), nullable); `vehicle_id` becomes required; unique
`(vehicle_id, measured_at)`. New table `ingest_unmatched` (above), owned by readings.

**Staff API:** `GET /ops/readings` takes `vehicle_id` **or** `order_id` (one required), `from`,
`to`, limit ≤ 1000. `ReadingRead` drops `sensor_id`, adds `order_id`, `device_id`.
`LatestReadingRead` drops `sensor_id`. `GET /ops/readings/unmatched` (admin): recent unmatched
batches, newest first.

**Service interface:** `previous_reading(vehicle_id, before)`, `last_measured_at(vehicle_id,
since)` (no-data check in incidents), `readings_between(...)`, `latest(...)`,
`temperature_buckets(...)`.

## Phase 4 contract (2026-12-02), pending "go": overrides the sections below where they differ
**Gateway format (confirmed sample, owner 2026-12-02)** — `POST /api/v1/ingest/readings`:
```json
{ "device_id": "THS-00017", "vehicle_plate": "RAE 451 B", "firmware": "1.4.2",
  "readings": [ { "measured_at": "2026-11-29T13:00:00Z", "temp_c": 4.2, "humidity_pct": 70,
      "door_open": false, "cooling_on": true,
      "location": { "lat": -1.9441, "lng": 30.0619, "speed_kmh": 48 },
      "battery_pct": 88, "power_source": "vehicle", "signal_dbm": -77 } ] }
```
- The `kulmax_v1` **adapter** maps it to internal `ReadingIn` (temperature, humidity, door,
  cooling, battery, power source, signal) + optional `PositionIn` (lat, lng, speed). A new
  gateway format later = one new adapter.
- Auth: header `X-Device-Token` (the sensor's token). `device_id` must match the token's sensor,
  else 401. The truck comes from the **sensor registry**; `vehicle_plate` is ignored for routing
  and only logged as a warning when it differs. `firmware` is stored on the sensor.
- Batches up to 500 readings (late batches after signal loss accepted), processed in
  `measured_at` order; duplicates (sensor, measured_at) ignored; per-reading problems go to
  `rejected` without failing the batch. Readings more than 5 min in the future are rejected.
- `location` missing, `null`, or `0,0` → the temperature is stored, the position skipped.
- Response `IngestResult` {accepted, duplicates, rejected: [{index, reason}], positions}.

`readings` table gains: humidity_pct (smallint, nullable), door_open (bool, nullable),
cooling_on (bool, nullable), battery_pct (smallint, nullable), power_source (varchar(20),
nullable: `vehicle` | `battery` | other text), signal_dbm (smallint, nullable).

**API (staff):** `GET /ops/readings` (admin, dispatcher; `vehicle_id` or `sensor_id`, `from`,
`to`, limit ≤ 1000) → `Page[ReadingRead]`; `GET /ops/readings/latest` → one per active
cold-chain truck. `ReadingRead` = frontend shape {id, sensor_id, vehicle_id, temperature_c,
measured_at, received_at} **+** humidity_pct, door_open, cooling_on, battery_pct, power_source,
signal_dbm. `LatestReadingRead` adds the same extras and the truck's latest position.

## Purpose
Store temperature readings sent by sensors through the GSM gateway, and serve temperature
history. The gateway payload format is not decided, so ingest goes through adapters that
produce a clean internal `ReadingIn`.

## Data model
`readings`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| sensor_id | uuid | fk sensors |
| vehicle_id | uuid | nullable; snapshot of the sensor's vehicle at ingest |
| temperature_c | numeric(5,2) | not null |
| measured_at | timestamptz | from the device |
| received_at | timestamptz | server time at ingest |
| created_at, updated_at | timestamptz | |
Unique `(sensor_id, measured_at)`. Index `(vehicle_id, measured_at desc)`.
(Volume: ~10 sensors × 1 reading/min ≈ 5M rows/year. Partitioning not needed yet.)

Internal schema `ReadingIn` {measured_at: aware datetime, temperature_c: Decimal}.

## Endpoints
| method | path | roles | request | response | errors |
|---|---|---|---|---|---|
| POST | `/api/v1/ingest/readings` | device token (`X-Device-Token` header), no user JWT | one reading or a list (max 1000), format per adapter; first adapter: JSON `{"readings": [{"measured_at", "temperature_c"}]}` or a single object | `IngestResult` {accepted, duplicates, rejected: [{index, reason}]} | 401 `invalid_device_token`, 422 |
| GET | `/api/v1/ops/readings` | admin, staff | `vehicle_id` or `sensor_id` (one required), `from`, `to`, page, limit (max 1000 here) | `Page[ReadingRead]` ordered by measured_at | 422 |
| GET | `/api/v1/ops/readings/latest` | admin, staff | | `list[LatestReadingRead]` one per active cold-chain vehicle | |

## Business rules
1. Ingest authenticates the device by its token (sensors.service), never by a user JWT.
2. Accepts one or many readings; gateways buffer during signal loss and send late batches.
3. Each stored reading has `measured_at` (device) and `received_at` (server), `sensor_id`, and the
   sensor's current `vehicle_id` as a snapshot.
4. Exact duplicates (same sensor + measured_at) are ignored and counted as `duplicates`
   (`INSERT ... ON CONFLICT DO NOTHING`), so gateway retries are safe.
5. Readings are processed in `measured_at` order within a batch.
6. After storing, call `sensors.mark_seen(sensor_id, max(measured_at))` (updates last_seen_at,
   closes any open offline period).
7. For every newly stored reading publish `reading.recorded`; alert evaluation happens in
   `incidents`, not here.
8. Proposed: reject readings with `measured_at` more than 5 minutes in the future (clock error),
   reported in `rejected`, the rest of the batch is still stored.
9. Adding a gateway format = one new adapter in `adapters.py` mapping raw payload → `list[ReadingIn]`.

## Service interface
- `get_previous_reading(session, sensor_id, before: measured_at)` (blip filter in incidents)
- `get_latest_by_vehicle(...)` (dashboard), `list_readings(...)` (reports)

## Events published / consumed
- Publishes `reading.recorded` {reading_id, sensor_id, vehicle_id, temperature_c, measured_at}
- Consumes none.

## Jobs
None.

## Acceptance criteria
- [ ] Valid token + single reading → stored with measured_at, received_at, sensor_id, vehicle snapshot
- [ ] Batch of readings accepted in one request
- [ ] Missing / wrong / rotated / inactive-sensor token → 401
- [ ] A user JWT is not accepted on ingest
- [ ] Duplicate (sensor, measured_at) ignored and counted; retrying the same batch stores nothing new
- [ ] `last_seen_at` updated to the newest measured_at; never moves backwards on a late batch
- [ ] Open offline period closed by the next reading
- [ ] `reading.recorded` published once per new reading, in measured_at order
- [ ] Moving the sensor afterwards does not change stored vehicle snapshots
- [ ] History endpoint filters by vehicle/sensor and time range

## Open questions
- **GSM gateway model and payload format (HTTP, MQTT or SMS)** — decides the first real adapter.
  If MQTT or SMS, a bridge process (or SMS provider webhook) will post into the same service.
- Reading interval of the sensors (affects offline timing and storage)?
- Retention: keep raw readings forever, or downsample after N months?
- Future-timestamp rule (rule 8): confirm the 5-minute tolerance.
