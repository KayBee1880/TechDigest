"""One-time setup: creates (or updates) a read-only Postgres role on Neon for the
monitoring Worker, so it never holds the same read-write credential the main app uses.

Run manually, once:
    python -m scripts.create_monitor_role
"""

import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()


def create_monitor_role() -> None:
    engine = create_engine(os.environ["NEON_DATABASE_URL"])
    password = os.environ["MONITOR_DB_PASSWORD"]

    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname='techdigest_monitor'")
        ).first()
        if exists:
            print("Role already exists, updating password and grants")
            conn.execute(
                text(f"ALTER ROLE techdigest_monitor WITH LOGIN PASSWORD '{password}'")
            )
        else:
            conn.execute(
                text(f"CREATE ROLE techdigest_monitor WITH LOGIN PASSWORD '{password}'")
            )

        conn.execute(text("GRANT CONNECT ON DATABASE neondb TO techdigest_monitor"))
        conn.execute(text("GRANT USAGE ON SCHEMA public TO techdigest_monitor"))
        conn.execute(text("GRANT SELECT ON ALL TABLES IN SCHEMA public TO techdigest_monitor"))
        conn.execute(
            text(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                "GRANT SELECT ON TABLES TO techdigest_monitor"
            )
        )
        print("Role configured with read-only access to all tables in 'public'.")


if __name__ == "__main__":
    create_monitor_role()
