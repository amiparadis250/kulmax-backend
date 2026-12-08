# seed_data

Real business data loaded into the database with a command (not test data).

| File | What | Load with |
|---|---|---|
| `sales-2026-07-to-11.csv` | The sales sheet (Excel saved as CSV): 140 paid trips, 1 Jul – 20 Nov 2026 | `python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email <ernest's email> [--apply]` |

The folder is copied into the backend image, so on the server:

    dc exec api python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email ernest@kulmax.rw          # check
    dc exec api python tasks.py import-sales seed_data/sales-2026-07-to-11.csv --recorder-email ernest@kulmax.rw --apply  # insert

Rows already in the database (same payment reference) are skipped, so running it again is safe.
These files hold client names and payment references: keep this repository private.
