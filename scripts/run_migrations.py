"""Standalone helper script to apply PostgreSQL migrations."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ingestor.migrate import run_migrations


def main() -> None:
    database_url = os.environ.get(
        "DATABASE_URL",
        "postgresql://postgres:postgres@localhost:5432/retail_investment",
    )
    applied = run_migrations(database_url=database_url)
    if applied:
        print(f"Applied migrations: {', '.join(applied)}")
    else:
        print("All migrations already applied.")


if __name__ == "__main__":
    main()
