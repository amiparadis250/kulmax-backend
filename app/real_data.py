"""Switch a database from sample data to the real data: `python tasks.py real-data`.

Runs the two steps in order:
1. `remove-sample` (app/remove_sample.py): erase the test data made by `seed-sample`;
2. `import-sales` (app/import_sales.py): insert the real sales sheet from `seed_data/`, the
   newest `--orders` sales (10) also becoming delivered, paid orders linked to them.

Without `--apply` both only show what they would do. Take a backup first (`./backup.sh`).

    python tasks.py real-data --recorder-email ernest@kulmax.com            # look
    python tasks.py real-data --recorder-email ernest@kulmax.com --apply    # do it
"""

import argparse
import sys
from pathlib import Path

from app import import_sales, remove_sample

SHEET = Path("seed_data/sales-2026-07-to-11.csv")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="real-data", description=__doc__.split("\n")[0])
    parser.add_argument("--recorder-email", required=True, help="Ernest's account email")
    parser.add_argument("--file", type=Path, default=SHEET, help=f"Sales sheet (default {SHEET})")
    parser.add_argument("--orders", type=int, default=10, help="Newest sales that become orders")
    parser.add_argument("--apply", action="store_true", help="Do it (default: only show)")
    args = parser.parse_args(argv)
    flag = ["--apply"] if args.apply else []

    print("=== 1. Test data (seed-sample) ===")
    if remove_sample.main(flag) != 0:
        return 1
    print("\n=== 2. Real sales sheet ===")
    return import_sales.main(
        [
            str(args.file),
            "--recorder-email",
            args.recorder_email,
            "--orders",
            str(args.orders),
            *flag,
        ]
    )


if __name__ == "__main__":
    sys.exit(main())
