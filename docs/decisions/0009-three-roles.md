# 0009. Three roles: admin, dispatcher, accountant

Date: 2026-12-01 · Status: accepted · Supersedes: 0008 · Amends: 0007

## Context
Kulmax starts with a small team and a minimal product. Five roles (`admin`, `manager`, `staff`,
`accountant`, `owner`) were more than the business needs: the person who runs the business both
watches performance and takes the manager's decisions. The operations app now has three roles.

## Decision
1. Roles are `admin`, `staff` (the dispatcher) and `accountant`. `manager` and `owner` are removed
   (migration `0006`); existing managers and owners become admins.
2. The admin takes the manager's decisions (resolve incidents, deactivate clients, change an
   order's price after confirmation, every report) and gets the business dashboard that was the
   owner's.
3. Role groups in `core/roles.py`: `ALL_ROLES` = admin, staff, accountant; `OPERATIONS` = admin,
   staff; `FINANCE` = admin, accountant; `MANAGERS` = `ADMINS` = admin. The read-only groups of
   ADR 0008 (`FLEET_READERS`, `SALES_READERS`, `REPORT_READERS`) are removed: GET routes use the
   same groups as the writes.
4. Everywhere ADR 0007's table says "admin, manager", read "admin".

## Consequences
- Fewer roles to test and explain; one person can run the business from the admin account.
- A read-only role can be added back later as its own decision, with its own reader groups.
