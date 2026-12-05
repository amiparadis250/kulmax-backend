"""Business rules for `vehicles`; the only module other features may call.

See docs/specs/vehicles.md.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BusinessRuleError, ConflictError, NotFoundError
from app.core.pagination import PageParams
from app.features.vehicles import repository
from app.features.vehicles.models import Vehicle, VehicleType
from app.features.vehicles.schemas import VehicleCreate, VehicleUpdate, normalize_plate


def _plate_taken() -> ConflictError:
    return ConflictError(
        "A vehicle with this plate already exists",
        code="plate_taken",
        details={"fields": {"plate": "Another truck already has this plate"}},
    )


async def get_vehicle(session: AsyncSession, vehicle_id: uuid.UUID) -> Vehicle:
    vehicle = await repository.get(session, vehicle_id)
    if vehicle is None:
        raise NotFoundError("Vehicle not found", details={"vehicle_id": str(vehicle_id)})
    return vehicle


async def ensure_vehicle_selectable(session: AsyncSession, vehicle_id: uuid.UUID) -> Vehicle:
    """For orders and sales: the truck exists (404) and is still in use (422)."""
    vehicle = await get_vehicle(session, vehicle_id)
    if not vehicle.is_active:
        raise BusinessRuleError("This vehicle is no longer in use", code="vehicle_inactive")
    return vehicle


async def active_vehicle_by_plate(session: AsyncSession, plate: str) -> Vehicle | None:
    """The active truck with this plate, written any way (`RAE 451 B`, `rae451b`); else None.
    Readings from the hardware gateway are matched to trucks this way (readings.md)."""
    try:
        normalised = normalize_plate(plate)
    except ValueError:
        return None
    vehicle = await repository.get_by_plate(session, normalised)
    return vehicle if vehicle is not None and vehicle.is_active else None


async def plates_by_ids(
    session: AsyncSession, ids: set[uuid.UUID], *, active_only: bool = False
) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {
        v.id: v.plate
        for v in await repository.get_many(session, ids)
        if v.is_active or not active_only
    }


async def list_vehicles(
    session: AsyncSession,
    params: PageParams,
    *,
    vehicle_type: VehicleType | None = None,
    in_service: bool | None = None,
    is_active: bool | None = None,
    search: str | None = None,
) -> tuple[Sequence[Vehicle], int]:
    return await repository.list_vehicles(
        session,
        offset=params.offset,
        limit=params.limit,
        vehicle_type=vehicle_type,
        in_service=in_service,
        is_active=is_active,
        search=search,
    )


async def create_vehicle(session: AsyncSession, data: VehicleCreate) -> Vehicle:
    if await repository.get_by_plate(session, data.plate) is not None:
        raise _plate_taken()
    vehicle = Vehicle(
        plate=data.plate,
        type=data.type,
        capacity_kg=data.capacity_kg,
        in_service=data.in_service,
        is_active=True,
    )
    session.add(vehicle)
    await session.commit()
    return await get_vehicle(session, vehicle.id)


async def update_vehicle(
    session: AsyncSession, vehicle_id: uuid.UUID, data: VehicleUpdate
) -> Vehicle:
    vehicle = await get_vehicle(session, vehicle_id)
    changes = data.model_dump(exclude_unset=True)
    # `capacity_kg: null` clears the capacity; every other field must keep a value.
    nulls = [name for name, value in changes.items() if value is None and name != "capacity_kg"]
    if nulls:
        raise BusinessRuleError(
            "Request validation failed",
            code="validation_error",
            details={"fields": dict.fromkeys(nulls, "Cannot be empty")},
        )
    plate = changes.get("plate")
    if plate and plate != vehicle.plate and await repository.get_by_plate(session, plate):
        raise _plate_taken()
    for name, value in changes.items():
        setattr(vehicle, name, value)
    await session.commit()
    return await get_vehicle(session, vehicle.id)


async def set_in_service(session: AsyncSession, vehicle_id: uuid.UUID, in_service: bool) -> Vehicle:
    vehicle = await get_vehicle(session, vehicle_id)
    vehicle.in_service = in_service
    await session.commit()
    return await get_vehicle(session, vehicle.id)


async def monitored_vehicle_ids(session: AsyncSession) -> Sequence[uuid.UUID]:
    """Active, in-service, cold-chain trucks: the only ones with alerts and offline checks."""
    return await repository.monitored_ids(session)


async def is_monitored(session: AsyncSession, vehicle_id: uuid.UUID) -> bool:
    vehicle = await repository.get(session, vehicle_id)
    return bool(
        vehicle
        and vehicle.is_active
        and vehicle.in_service
        and vehicle.type == VehicleType.COLD_CHAIN
    )
