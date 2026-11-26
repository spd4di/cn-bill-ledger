"""SQLite storage layer for personal finance transactions."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Optional

from .models import Transaction

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS transactions (
    tx_uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    tx_time TEXT NOT NULL,
    tx_date TEXT NOT NULL,
    direction TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    counterparty TEXT NOT NULL,
    item TEXT NOT NULL,
    raw_category TEXT NOT NULL,
    payment_method TEXT NOT NULL,
    status TEXT NOT NULL,
    trade_no TEXT NOT NULL,
    merchant_no TEXT NOT NULL,
    note TEXT NOT NULL,
    category TEXT NOT NULL,
    is_duplicate INTEGER NOT NULL DEFAULT 0,
    duplicate_of TEXT,
    dedup_reason TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date);
CREATE INDEX IF NOT EXISTS idx_tx_source ON transactions(source);
"""


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open SQLite database and ensure schema exists."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn


def upsert_transactions(
    conn: sqlite3.Connection, transactions: list[Transaction]
) -> tuple[int, int]:
    """Insert new transactions ignoring existing tx_uid rows.

    Returns (inserted_count, skipped_existing_count).
    """
    inserted = 0
    skipped = 0
    sql = """
        INSERT OR IGNORE INTO transactions (
            tx_uid, source, tx_time, tx_date, direction, amount_cents,
            counterparty, item, raw_category, payment_method, status,
            trade_no, merchant_no, note, category, is_duplicate,
            duplicate_of, dedup_reason, source_file
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    with conn:
        for tx in transactions:
            cur = conn.execute(
                sql,
                (
                    tx.tx_uid,
                    tx.source,
                    tx.tx_time,
                    tx.tx_date,
                    tx.direction,
                    tx.amount_cents,
                    tx.counterparty,
                    tx.item,
                    tx.raw_category,
                    tx.payment_method,
                    tx.status,
                    tx.trade_no,
                    tx.merchant_no,
                    tx.note,
                    tx.category,
                    tx.is_duplicate,
                    tx.duplicate_of,
                    tx.dedup_reason,
                    tx.source_file,
                ),
            )
            if cur.rowcount == 1:
                inserted += 1
            else:
                skipped += 1
    return inserted, skipped


def load_all_transactions(
    conn: sqlite3.Connection,
    month: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> list[Transaction]:
    """Load transactions optionally filtered by YYYY-MM or date range."""
    clauses: list[str] = []
    params: list[str] = []
    if month:
        clauses.append("tx_date LIKE ?")
        params.append(f"{month}%")
    if date_from:
        clauses.append("tx_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("tx_date <= ?")
        params.append(date_to)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM transactions {where} ORDER BY tx_time ASC, tx_uid ASC",
        params,
    ).fetchall()

    return [
        Transaction(
            tx_uid=r["tx_uid"],
            source=r["source"],
            tx_time=r["tx_time"],
            tx_date=r["tx_date"],
            direction=r["direction"],
            amount_cents=r["amount_cents"],
            counterparty=r["counterparty"],
            item=r["item"],
            raw_category=r["raw_category"],
            payment_method=r["payment_method"],
            status=r["status"],
            trade_no=r["trade_no"],
            merchant_no=r["merchant_no"],
            note=r["note"],
            category=r["category"],
            is_duplicate=r["is_duplicate"],
            duplicate_of=r["duplicate_of"],
            dedup_reason=r["dedup_reason"],
            source_file=r["source_file"],
        )
        for r in rows
    ]


def save_dedup_and_categories(
    conn: sqlite3.Connection, transactions: list[Transaction]
) -> None:
    """Persist updated direction, category, and dedup fields in one transaction."""
    sql = """
        UPDATE transactions
        SET direction = ?, category = ?, is_duplicate = ?, duplicate_of = ?, dedup_reason = ?
        WHERE tx_uid = ?
    """
    with conn:
        conn.executemany(
            sql,
            [
                (
                    tx.direction,
                    tx.category,
                    tx.is_duplicate,
                    tx.duplicate_of,
                    tx.dedup_reason,
                    tx.tx_uid,
                )
                for tx in transactions
            ],
        )
