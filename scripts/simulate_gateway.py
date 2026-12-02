"""Gateway simulator: drives demo trucks and posts readings in the real gateway format.

    uv run python tasks.py simulate-gateway                 # 3 trucks, a reading every 5 s
    uv run python tasks.py simulate-gateway --with-orders   # + a cold-chain order per truck
    uv run python tasks.py simulate-gateway --interval 2 --steps 120

Development only. Needs the API running (`tasks.py dev`) and the demo admin (`tasks.py seed-demo`).
Each run makes sure the trucks (RAE451B → Huye, RAD220C → Musanze, RAC330D → Rwamagana) and their
sensors exist, rotates the sensors' tokens to get fresh ones, then sends one reading per truck per
tick with `measured_at` = now, exactly as the gateway would:

    {"device_id": "THS-00017", "vehicle_plate": "RAE 451 B", "firmware": "1.4.2",
     "readings": [{"measured_at": ..., "temp_c": 4.2, "humidity_pct": 70, "door_open": false,
                   "cooling_on": true, "location": {"lat": ..., "lng": ..., "speed_kmh": 48},
                   "battery_pct": 88, "power_source": "vehicle", "signal_dbm": -77}]}

Scenarios: the Huye truck's cooling fails mid-route (temperature breach → incident when it carries a
cold-chain order); the Musanze truck stops with its door open for a few ticks; Rwamagana is normal.
"""

import argparse
import math
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings

KIGALI = (-1.9441, 30.0619)


@dataclass
class Truck:
    plate: str
    device_id: str
    route: list[tuple[float, float]]
    breach: range = range(0)  # ticks with failed cooling
    door_stop: range = range(0)  # ticks parked with the door open
    vehicle_id: str = ""
    token: str = ""
    temp: float = 4.0
    battery: float = 92.0
    log: list[str] = field(default_factory=list)


def _trucks() -> list[Truck]:
    return [
        Truck(
            "RAE451B",
            "THS-00017",
            [
                KIGALI,
                (-2.0870, 29.9520),
                (-2.2200, 29.8600),
                (-2.4000, 29.7800),
                (-2.5967, 29.7394),
            ],
            breach=range(12, 18),
        ),
        Truck(
            "RAD220C",
            "THS-00018",
            [
                KIGALI,
                (-1.8600, 29.9900),
                (-1.7500, 29.8600),
                (-1.6000, 29.7300),
                (-1.4998, 29.6344),
            ],
            door_stop=range(8, 12),
        ),
        Truck(
            "RAC330D",
            "THS-00019",
            [KIGALI, (-1.9600, 30.1500), (-1.9550, 30.2800), (-1.9487, 30.4347)],
        ),
    ]


def _point(route: list[tuple[float, float]], progress: float) -> tuple[float, float]:
    """Position along the route, 0 → start, 1 → end (straight lines between waypoints)."""
    progress = min(max(progress, 0.0), 1.0) * (len(route) - 1)
    i = min(int(progress), len(route) - 2)
    t = progress - i
    (a_lat, a_lng), (b_lat, b_lng) = route[i], route[i + 1]
    return a_lat + (b_lat - a_lat) * t, a_lng + (b_lng - a_lng) * t


def _ensure(api: httpx.Client, headers: dict[str, str], truck: Truck) -> None:
    trucks = api.get("/ops/vehicles", params={"q": truck.plate}, headers=headers).json()["items"]
    found = next((v for v in trucks if v["plate"] == truck.plate), None)
    if found is None:
        found = api.post(
            "/ops/vehicles", json={"plate": truck.plate, "type": "cold_chain"}, headers=headers
        ).json()
    if not found["in_service"] or not found["is_active"]:
        api.patch(
            f"/ops/vehicles/{found['id']}",
            json={"in_service": True, "is_active": True},
            headers=headers,
        )
    truck.vehicle_id = found["id"]

    sensors = api.get("/ops/sensors", params={"limit": 100}, headers=headers).json()["items"]
    sensor = next((s for s in sensors if s["device_id"] == truck.device_id), None)
    if sensor is None:
        created = api.post(
            "/ops/sensors",
            json={"device_id": truck.device_id, "vehicle_id": truck.vehicle_id},
            headers=headers,
        )
        created.raise_for_status()
        truck.token = created.json()["device_token"]
        return
    if sensor["vehicle_id"] != truck.vehicle_id or not sensor["is_active"]:
        api.patch(
            f"/ops/sensors/{sensor['id']}",
            json={"vehicle_id": truck.vehicle_id, "is_active": True},
            headers=headers,
        )
    truck.token = api.post(f"/ops/sensors/{sensor['id']}/rotate-token", headers=headers).json()[
        "device_token"
    ]


def _dispatch_order(api: httpx.Client, headers: dict[str, str], truck: Truck) -> str:
    when = (datetime.now(UTC) + timedelta(hours=3)).date().isoformat()
    order = api.post(
        "/ops/orders",
        json={
            "contact_name": "Simulator",
            "contact_phone": "+250788000000",
            "service_type": "cold_chain",
            "pickup_location": "Kigali depot",
            "destination": f"Route of {truck.plate}",
            "min_temp_c": 2,
            "max_temp_c": 8,
            "lines": [{"description": "Fresh milk (simulated)", "quantity": "1,000 L"}],
        },
        headers=headers,
    ).json()
    status = f"/ops/orders/{order['id']}/status"
    api.post(
        status,
        json={
            "status": "confirmed",
            "collection_date": when,
            "driver_name": "Sim Driver",
            "driver_phone": "+250788000001",
            "agreed_price_rwf": 300000,
        },
        headers=headers,
    ).raise_for_status()
    api.post(
        status, json={"status": "dispatched", "vehicle_id": truck.vehicle_id}, headers=headers
    ).raise_for_status()
    return str(order["reference"])


def _reading(truck: Truck, tick: int, steps: int, rng: random.Random) -> dict[str, Any]:
    parked = tick in truck.door_stop
    progress = tick / max(steps - 1, 1)
    lat, lng = _point(truck.route, progress)
    if tick in truck.breach:
        truck.temp = min(truck.temp + 1.4, 13.5)  # cooling failed: warming up
    elif parked:
        truck.temp = min(truck.temp + 0.6, 7.5)  # door open: warms a little
    else:
        truck.temp += (4.5 - truck.temp) * 0.35 + rng.uniform(-0.25, 0.25)
    truck.battery = max(truck.battery - 0.05, 20)
    speed = 0.0 if parked else round(35 + 25 * abs(math.sin(tick / 3)) + rng.uniform(-5, 5), 1)
    return {
        "measured_at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "temp_c": round(truck.temp, 1),
        "humidity_pct": rng.randint(66, 76),
        "door_open": parked,
        "cooling_on": tick not in truck.breach,
        "location": {"lat": round(lat, 5), "lng": round(lng, 5), "speed_kmh": speed},
        "battery_pct": round(truck.battery),
        "power_source": "vehicle",
        "signal_dbm": rng.randint(-88, -70),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--api", default="http://localhost:8000/api/v1")
    parser.add_argument("--interval", type=float, default=5.0, help="seconds between readings")
    parser.add_argument("--steps", type=int, default=40, help="readings per truck (start → end)")
    parser.add_argument(
        "--with-orders", action="store_true", help="dispatch a 2-8 °C order on each truck"
    )
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    settings = get_settings()
    if settings.app_env == "production":
        print("The simulator is for development only.", file=sys.stderr)
        return 1
    rng = random.Random(args.seed)  # noqa: S311 - simulated data, not security
    with httpx.Client(base_url=args.api, timeout=15) as api:
        login = api.post(
            "/ops/auth/login",
            json={"email": "admin@demo.kulmax.rw", "password": settings.seed_demo_password},
        )
        if login.status_code != 200:
            print(
                "Log in as admin@demo.kulmax.rw failed: run `tasks.py seed-demo` first.",
                file=sys.stderr,
            )
            return 1
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        trucks = _trucks()
        for truck in trucks:
            _ensure(api, headers, truck)
            note = f" carrying {_dispatch_order(api, headers, truck)}" if args.with_orders else ""
            print(f"{truck.plate} ({truck.device_id}) ready{note}")

        for tick in range(args.steps):
            for truck in trucks:
                reading = _reading(truck, tick, args.steps, rng)
                body = {
                    "device_id": truck.device_id,
                    "vehicle_plate": f"{truck.plate[:3]} {truck.plate[3:6]} {truck.plate[6:]}",
                    "firmware": "1.4.2",
                    "readings": [reading],
                }
                r = api.post("/ingest/readings", json=body, headers={"X-Device-Token": truck.token})
                flag = " door open" if reading["door_open"] else ""
                flag += " COOLING OFF" if not reading["cooling_on"] else ""
                step = f"[{tick + 1:>3}/{args.steps}]"
                print(f"{step} {truck.plate} {reading['temp_c']:>5} °C{flag} → {r.status_code}")
            time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
