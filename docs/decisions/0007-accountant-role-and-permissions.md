# 0007. Accountant role and the staff permission table

Date: 2026-11-29 · Status: accepted, amended by 0009 (no manager role: read "admin, manager" as "admin")

## Context
The operations app gives each staff role its own dashboard and menus. Until now the backend had
three roles (`admin`, `manager`, `staff`) and most draft specs allowed "all roles" everywhere.
Kulmax also needs an **accountant**: someone who records sales and reads sales reports, but does
not handle orders, reply to clients or watch the fleet. The permission table below was agreed
for the operations app; the backend must enforce the same rules (the frontend only hides things).

## Decision
1. Roles are `admin`, `manager`, `staff`, `accountant`. `staff` is the **dispatcher** (the
   operations app labels it "Dispatcher"); the stored value stays `staff`.
2. Role groups in `core/roles.py`:
   - `ALL_ROLES` = admin, manager, staff, accountant
   - `OPERATIONS` = admin, manager, staff (orders, messages, fleet, incidents)
   - `FINANCE` = admin, manager, accountant (sales)
   - `MANAGERS` = admin, manager; `ADMINS` = admin
3. Permission table (frontend permission → allowed roles → backend enforcement):

| Permission | Roles | Backend |
|---|---|---|
| `dashboard.view` | all | `GET /ops/dashboard`: all roles; content filtered per role |
| `orders.view` | all | `GET /ops/orders`, `/ops/orders/{id}`: ALL_ROLES |
| `orders.manage`, `orders.create` | admin, manager, staff | `POST /ops/orders`, `PATCH`, `POST .../status`: OPERATIONS |
| `messages.read` | all | `GET .../messages`: ALL_ROLES |
| `messages.write` | admin, manager, staff | `POST .../messages`, `POST .../messages/read`: OPERATIONS |
| `clients.view` | all | `GET /ops/clients[/{id}]`: ALL_ROLES (implemented) |
| `clients.deactivate` | admin, manager | deactivate / reactivate: MANAGERS (implemented) |
| `fleet.view` | admin, manager, staff | readings, sensors (read), incidents (read), limit history: OPERATIONS |
| `incidents.acknowledge` | admin, manager, staff | `POST .../acknowledge`: OPERATIONS |
| `incidents.resolve` | admin, manager | `POST .../resolve`: MANAGERS |
| `limits.edit` | admin, manager | `PUT /ops/vehicles/{id}/temperature-limits`: MANAGERS |
| `vehicles.service_toggle` | admin, manager, staff | new `PUT /ops/vehicles/{id}/in-service`: OPERATIONS |
| `sales.view`, `sales.record` | admin, manager, accountant | `/ops/sales`: FINANCE |
| `reports.all` | admin, manager | orders / temperatures / incidents / offline-periods reports: MANAGERS |
| `reports.sales` | admin, manager, accountant | `GET /ops/reports/sales`: FINANCE |
| `admin.users`, `admin.vehicles`, `admin.sensors`, `admin.settings` | admin | users, vehicle create/PATCH, sensors write, notification settings: ADMINS |

Vehicle **reads** (`GET /ops/vehicles[/{id}]`) stay ALL_ROLES: the accountant picks a vehicle
when recording a sale.

## Consequences
- Migration `0004` widens the `users.role` CHECK constraint. Existing users are unaffected.
- Each feature spec states its roles with these groups; every role-restricted route gets a
  test per role (allowed → 2xx, others → 403), as for `users` and `clients`.
- `staff` no longer records sales or edits temperature limits (both were "all roles" in drafts).
- The dashboard and the notification feed return only what the caller's role may see.
- Not decided here (specced when the pages are built): staff editing their own profile
  (`PATCH /ops/auth/me`, open question in `users.md`), a per-user "WhatsApp alerts" switch
  (alerts currently go to managers/admins with a phone, see `notifications.md`), and a
  fleet-wide "recent limit changes" list.
