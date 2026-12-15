# seed_data

Real business data loaded into the database with a command (not test data).

| File | What | Load with |
|---|---|---|
| `sales-2026-07-to-11.csv` | The sales sheet (Excel saved as CSV): 140 paid trips, 1 Jul – 20 Nov 2026 | `python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email <ernest's email> [--apply]` |
| `expenses-2026-07-to-11.csv` | The expenses sheet: 693 expenses paid by MTN MoMo (Fuel, Maintenance and spares, Mileage), 1 Jul – 30 Nov 2026, RWF 41,265,304 | `python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email <ernest's email> [--apply]` |

The folder is copied into the backend image, so on the server:

    dc exec api python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email ernest@kulmax.rw          # check
    dc exec api python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email ernest@kulmax.rw --apply  # insert

    dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email ernest@kulmax.com          # check
    dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email ernest@kulmax.com --apply  # insert

Rows already in the database (same payment reference) are skipped, so running it again is safe.
The expenses go to the money account named like "paid through" (MTN MoMo -> "MTN MOMO"); create it
in Finance -> Accounts first. The first copy of this sheet had merchant numbers spoiled by Excel
(2.50795E+11); this one is complete. On a database imported from the first copy, fill them in
(only missing merchants, nothing else changes):

    dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email ernest@kulmax.com --fill-merchants --apply

To undo the whole expenses import (deletes every imported expense, its payment, and the
Maintenance and spares / Mileage categories if unused; expenses entered in the app stay):

    dc exec api python tasks.py import-expenses seed_data/expenses-2026-07-to-11.csv --recorder-email admin@kulmax.com --remove --apply

These files hold client names and payment references: keep this repository private.
