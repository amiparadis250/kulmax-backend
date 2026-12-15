"""Cross-platform task runner (replaces a Makefile; works on Windows).

Usage: uv run python tasks.py <task> [extra args]

Tasks:
  dev         run the API with auto-reload
  worker      run the scheduled-jobs worker
  test        run pytest (extra args are passed through)
  lint        ruff check + ruff format --check + mypy
  format      ruff format + ruff check --fix
  createdb    create the DATABASE_URL database if missing
  migrate     alembic upgrade head
  makemigration "message"   alembic revision --autogenerate
  seed-admin  create the first admin user (see --help)
  seed-user   create a staff account of any role: --email --full-name --role [--phone]
  change-email  give a staff account a new login email: OLD NEW
  seed-demo   development only: demo staff per role + demo clients (SEED_DEMO_PASSWORD)
  create-api-key  API key for the hardware gateway (--name, --mode test|live)
  seed-sample sample staff, clients, trucks, orders, sales, readings (see app/sample_data.py)
  remove-sample  delete the sample data (dry run unless --apply; app/remove_sample.py)
  import-sales   import the real sales sheet CSV (dry run unless --apply; app/import_sales.py)
  import-expenses  import the real expenses sheet CSV (dry run unless --apply)
  real-data      both: remove-sample, then import seed_data/ sales + 10 orders (--recorder-email)
  seed-incidents example incidents + readings on 3 imported cold-chain trips (--admin-email)
  seed-finance   3 test money accounts + 5 test expenses / payables (--admin-email; --remove)
  simulate-gateway  development only: drive demo trucks, post gateway readings (see --help)
"""

import subprocess
import sys

PY = sys.executable

TASKS: dict[str, list[list[str]]] = {
    "dev": [[PY, "-m", "uvicorn", "app.main:app", "--reload"]],
    "worker": [[PY, "-m", "app.worker"]],
    "test": [[PY, "-m", "pytest"]],
    "lint": [
        [PY, "-m", "ruff", "check", "."],
        [PY, "-m", "ruff", "format", "--check", "."],
        [PY, "-m", "mypy"],
    ],
    "format": [[PY, "-m", "ruff", "format", "."], [PY, "-m", "ruff", "check", "--fix", "."]],
    "createdb": [[PY, "-m", "app.core.createdb"]],
    "migrate": [[PY, "-m", "alembic", "upgrade", "head"]],
    "makemigration": [[PY, "-m", "alembic", "revision", "--autogenerate", "-m"]],
    "seed-admin": [[PY, "-m", "app.features.users.cli", "seed-admin"]],
    "seed-user": [[PY, "-m", "app.features.users.cli", "seed-user"]],
    "change-email": [[PY, "-m", "app.features.users.cli", "change-email"]],
    "seed-demo": [[PY, "-m", "app.features.users.cli", "seed-demo"]],
    "create-api-key": [[PY, "-m", "app.features.api_keys.cli", "create"]],
    "seed-sample": [[PY, "-m", "app.sample_data"]],
    "remove-sample": [[PY, "-m", "app.remove_sample"]],
    "import-sales": [[PY, "-m", "app.import_sales"]],
    "import-expenses": [[PY, "-m", "app.import_expenses"]],
    "real-data": [[PY, "-m", "app.real_data"]],
    "seed-incidents": [[PY, "-m", "app.seed_incidents"]],
    "seed-finance": [[PY, "-m", "app.seed_finance"]],
    "simulate-gateway": [[PY, "scripts/simulate_gateway.py"]],
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in TASKS:
        print(__doc__)
        return 1
    name, extra = sys.argv[1], sys.argv[2:]
    commands = TASKS[name]
    for i, cmd in enumerate(commands):
        # extra args go to the last command of the task
        full = cmd + extra if i == len(commands) - 1 else cmd
        code = subprocess.call(full)  # noqa: S603
        if code != 0:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
