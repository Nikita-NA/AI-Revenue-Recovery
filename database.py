"""SQLite database helpers and schema initialization."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DATABASE_PATH = os.getenv("DATABASE_PATH", "./revenue_recovery.db")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_session():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(clear_existing: bool = False) -> None:
    """Create tables if they don't exist."""
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    with db_session() as conn:
        if clear_existing:
            conn.execute("DROP TABLE IF EXISTS audit_log")
            conn.execute("DROP TABLE IF EXISTS failed_payments")

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS failed_payments (
                payment_id        TEXT PRIMARY KEY,
                customer_name     TEXT NOT NULL,
                amount            REAL NOT NULL,
                subscription_plan TEXT NOT NULL,
                failure_code      TEXT NOT NULL,
                failure_reason    TEXT NOT NULL,
                timestamp         TEXT NOT NULL,
                retry_count       INTEGER NOT NULL DEFAULT 0,
                card_type         TEXT NOT NULL,
                last_contacted_at TEXT,
                status            TEXT NOT NULL DEFAULT 'pending',
                recovery_amount   REAL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                payment_id    TEXT NOT NULL,
                stage         TEXT NOT NULL,
                timestamp     TEXT NOT NULL,
                reasoning     TEXT NOT NULL,
                action_taken  TEXT,
                result        TEXT,
                FOREIGN KEY (payment_id) REFERENCES failed_payments(payment_id)
            );

            CREATE INDEX IF NOT EXISTS idx_audit_payment
                ON audit_log(payment_id);
            CREATE INDEX IF NOT EXISTS idx_payments_status
                ON failed_payments(status);
            """
        )


def write_audit_log(
    conn: sqlite3.Connection,
    payment_id: str,
    stage: str,
    reasoning: str,
    action_taken: str | None = None,
    result: str | None = None,
) -> None:
    from datetime import datetime, timezone

    conn.execute(
        """
        INSERT INTO audit_log (payment_id, stage, timestamp, reasoning, action_taken, result)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            payment_id,
            stage,
            datetime.now(timezone.utc).isoformat(),
            reasoning,
            action_taken,
            result,
        ),
    )
