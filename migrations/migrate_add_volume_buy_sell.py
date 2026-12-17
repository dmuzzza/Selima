"""Add market_data.volume_buy and market_data.volume_sell (PostgreSQL).

Optional split of the bar volume by trade direction, in lots. Columns are
nullable: rows loaded before this migration keep NULL until the history is
reloaded from the API.

Idempotent: safe to run multiple times. Connection settings come from the
standard PG_* environment variables; no credentials are printed.

Usage:
    uv run python migrations/migrate_add_volume_buy_sell.py
"""

import logging
import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("migrate_add_volume_buy_sell")

REQUIRED_ENV = ("PG_USER", "PG_PASSWORD", "PG_HOST", "PG_DBNAME")

STATEMENTS = (
    "ALTER TABLE market_data ADD COLUMN IF NOT EXISTS volume_buy BIGINT",
    "ALTER TABLE market_data ADD COLUMN IF NOT EXISTS volume_sell BIGINT",
)


def build_url() -> str:
    """Build the PostgreSQL URL from PG_* environment variables."""
    missing = [name for name in REQUIRED_ENV if not os.getenv(name)]
    if missing:
        raise RuntimeError(f"Missing environment variables: {', '.join(missing)}")

    return (
        f"postgresql+psycopg2://{os.getenv('PG_USER')}:{os.getenv('PG_PASSWORD')}"
        f"@{os.getenv('PG_HOST')}:5432/{os.getenv('PG_DBNAME')}?sslmode=require"
    )


def redact(message: str) -> str:
    """Remove the database password from an error message before logging."""
    password = os.getenv("PG_PASSWORD")
    if password and password in message:
        return message.replace(password, "***")
    return message


def main() -> None:
    load_dotenv()
    engine = create_engine(build_url(), pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            for statement in STATEMENTS:
                conn.execute(text(statement))
                log.info("applied: %s", statement)
    except Exception as exc:  # noqa: BLE001 - report and fail loudly
        log.error("migration failed: %s: %s", type(exc).__name__, redact(str(exc)))
        raise SystemExit(1) from None
    log.info("migration complete")


if __name__ == "__main__":
    main()
