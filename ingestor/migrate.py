"""Idempotent PostgreSQL migration runner for migrations/*.sql."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def _sql_sha256(sql_text: str) -> str:
    return hashlib.sha256(sql_text.encode("utf-8")).hexdigest()


def run_migrations(
    database_url: str | None = None,
    migrations_dir: Path | str | None = None,
) -> list[str]:
    """Apply all unapplied *.sql migrations in sorted order and record checksums."""
    if psycopg is None:
        raise RuntimeError("psycopg is required to run PostgreSQL migrations")

    dsn = database_url or os.environ.get(
        "DATABASE_URL",
        "postgresql://postgres:postgres@localhost:5432/retail_investment",
    )
    mig_path = Path(migrations_dir or DEFAULT_MIGRATIONS_DIR)
    sql_files = sorted(mig_path.glob("*.sql"))
    if not sql_files:
        raise FileNotFoundError(f"No .sql migration files found in {mig_path}")

    applied_now: list[str] = []
    with psycopg.connect(dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    filename    TEXT PRIMARY KEY,
                    sha256      VARCHAR(64) NOT NULL,
                    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
        conn.commit()

        for sql_file in sql_files:
            sql_text = sql_file.read_text(encoding="utf-8")
            checksum = _sql_sha256(sql_text)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT sha256 FROM schema_migrations WHERE filename = %s",
                    (sql_file.name,),
                )
                row = cur.fetchone()
                if row is not None:
                    if row[0] != checksum:
                        raise RuntimeError(
                            f"Migration checksum mismatch for {sql_file.name}: "
                            f"expected {row[0]}, found {checksum}"
                        )
                    continue

                cur.execute(sql_text)
                cur.execute(
                    "INSERT INTO schema_migrations (filename, sha256) VALUES (%s, %s)",
                    (sql_file.name, checksum),
                )
            conn.commit()
            applied_now.append(sql_file.name)

    return applied_now


if __name__ == "__main__":
    applied = run_migrations()
    print(f"Applied migrations: {applied}" if applied else "All migrations already up to date.")
