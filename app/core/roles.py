"""User roles. Shared by every router's `require_roles(...)`; owned conceptually by `users`.

Three roles (ADR 0009, which replaces the manager and owner roles of ADR 0007/0008):
- `admin` runs the business: every action, users and settings, every report.
- `staff` is the dispatcher (daily operations: orders, fleet, incidents); the operations app
  labels it "Dispatcher".
- `accountant` handles money: sales and sales reports, read-only elsewhere.
The permission table is in `docs/decisions/0007-accountant-role-and-permissions.md` as amended by
`docs/decisions/0009-three-roles.md`.
"""

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    STAFF = "staff"
    ACCOUNTANT = "accountant"


ALL_ROLES: tuple[Role, ...] = (Role.ADMIN, Role.STAFF, Role.ACCOUNTANT)
# Decisions that were the manager's (resolve incidents, deactivate clients, reports): admin.
MANAGERS: tuple[Role, ...] = (Role.ADMIN,)
ADMINS: tuple[Role, ...] = (Role.ADMIN,)
# Operations: handle orders, reply to clients, watch the fleet, acknowledge incidents.
OPERATIONS: tuple[Role, ...] = (Role.ADMIN, Role.STAFF)
# Money: record and view sales, sales reports.
FINANCE: tuple[Role, ...] = (Role.ADMIN, Role.ACCOUNTANT)
