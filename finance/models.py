"""Data model for normalized financial transactions."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Optional


def build_tx_uid(
    source: str,
    trade_no: str,
    tx_time: str,
    direction: str,
    amount_cents: int,
    counterparty: str,
    item: str,
    payment_method: str,
) -> str:
    """Build a deterministic SHA-256 unique identifier for a transaction."""
    clean_trade_no = trade_no.strip()
    if clean_trade_no:
        raw_key = f"{source}|{clean_trade_no}"
    else:
        raw_key = (
            f"{source}|{tx_time}|{direction}|{amount_cents}|"
            f"{counterparty.strip()}|{item.strip()}|{payment_method.strip()}"
        )
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


@dataclass
class Transaction:
    """Normalized transaction record across WeChat, Alipay, and bank statements."""

    tx_uid: str
    source: str
    tx_time: str
    tx_date: str
    direction: str  # expense | income | refund | transfer
    amount_cents: int
    counterparty: str
    item: str
    raw_category: str
    payment_method: str
    status: str
    trade_no: str
    merchant_no: str
    note: str
    category: str = "待分类"
    is_duplicate: int = 0
    duplicate_of: Optional[str] = None
    dedup_reason: str = ""
    source_file: str = ""

    @property
    def amount_yuan(self) -> float:
        return self.amount_cents / 100.0
