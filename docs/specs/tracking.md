# Tracking (GPS)
Status: agreed for Phase 4 (2026-12-02), pending "go"

## Phase 5 contract (2026-12-05)
`positions` drops `sensor_id`; unique `(vehicle_id, measured_at)`; `vehicle_id` required.
`record_positions(session, vehicle_id, points)`. Everything else unchanged.

## Purpose
Where each truck is: positions that arrive inside gateway readings (no separate GPS feed), the
latest position per truck for the live map, and route history. No Google paid APIs here
(Places, Geocoding, Routes): the map only draws points.

## Data model
`positions`
| column | type | constraints |
|---|---|---|
| id | uuid | pk |
| sensor_id | uuid | fk sensors |
| vehicle_id | uuid | snapshot of the sensor's truck |
| measured_at | timestamptz | from the reading |
| lat, lng | numeric(9,6) | decimal degrees; −90…90 / −180…180; never `0,0` |
| speed_kmh | numeric(5,1) | nullable, ≥ 0 |
| created_at, updated_at | timestamptz | |
Unique (sensor_id, measured_at). Index (vehicle_id, measured_at desc).

`vehicle_positions` (latest per truck): vehicle_id pk/fk, lat, lng, speed_kmh, heading_deg
(nullable, 0–359), measured_at. Updated **only when newer** (a late batch never moves a truck
backwards). **Heading** is computed on the server from the previous position when the truck moved
more than ~50 m; otherwise the previous heading is kept.

## Endpoints (staff: admin, dispatcher)
| method | path | request | response |
|---|---|---|---|
| GET | `/ops/tracking/latest` | | `list[VehiclePositionRead]` {vehicle_id, plate, lat, lng, speed_kmh, heading_deg, measured_at, stale (older than 10 min)} for active trucks with a position |
| GET | `/ops/tracking/route` | `vehicle_id`, `from`, `to` (required, ≤ 7 days) | `list[PositionRead]` {lat, lng, speed_kmh, measured_at} oldest first |

## Business rules
1. Positions come only from ingest (`readings` calls `tracking.service.record_positions`).
2. Missing / null / `0,0` locations are skipped; the temperature is still stored.
3. Latest position and heading never move backwards in time.
4. History is kept 90 days (retention job: Phase 6).

## Jobs
None in Phase 4.

## Acceptance criteria
- [ ] Ingested readings with a location create positions; `0,0` / null / missing skipped
- [ ] Latest position updates only with a newer `measured_at`; heading computed after > 50 m
- [ ] `/ops/tracking/latest` marks positions older than 10 min as `stale`
- [ ] Route history between two times, oldest first; > 7 days → 422
- [ ] Accountant → 403; client token → 401
