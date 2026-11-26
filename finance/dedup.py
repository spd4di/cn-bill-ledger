"""Cross-channel deduplication between wallet bills and bank statements."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import Transaction

_BANK_CARD_HINTS = ("银行", "信用卡", "储蓄卡", "借记卡")


def _parse_dt(tx: Transaction) -> datetime:
    return datetime.strptime(tx.tx_time, "%Y-%m-%d %H:%M:%S")


def _bank_text(tx: Transaction) -> str:
    return " ".join(
        p for p in (tx.counterparty, tx.item, tx.raw_category, tx.note) if p
    ).lower()


def _directions_compatible(bank_dir: str, wallet_dir: str) -> bool:
    if bank_dir == wallet_dir:
        return True
    inflow_dirs = {"income", "refund", "deposit_refund"}
    if bank_dir in inflow_dirs and wallet_dir in inflow_dirs:
        return True
    return False


def _channel_affinity_score(bank_text: str, wallet_source: str) -> int:
    if wallet_source == "wechat" and ("微信" in bank_text or "财付通" in bank_text):
        return 0
    if wallet_source == "alipay" and "支付宝" in bank_text:
        return 0
    return 1


def run_cross_channel_dedup(
    transactions: list[Transaction], rules: dict[str, Any]
) -> list[Transaction]:
    """Identify and mark bank rows that duplicate WeChat/Alipay transactions."""
    dedup_cfg = rules.get("dedup", {})
    before_days = int(dedup_cfg.get("bank_day_window_before", 1))
    after_days = int(dedup_cfg.get("bank_day_window_after", 2))
    gateway_keywords = [k.lower() for k in rules.get("gateway_keywords", [])]

    for tx in transactions:
        tx.is_duplicate = 0
        tx.duplicate_of = None
        tx.dedup_reason = ""

    active_dirs = {"expense", "income", "refund", "deposit_refund"}
    wallet_txs = [
        tx
        for tx in transactions
        if tx.source in {"wechat", "alipay"} and tx.direction in active_dirs
    ]
    bank_txs = [
        tx
        for tx in transactions
        if tx.source.startswith("bank:") and tx.direction in active_dirs
    ]

    used_wallet_uids: set[str] = set()
    wallet_dt_cache = {tx.tx_uid: _parse_dt(tx) for tx in wallet_txs}

    for bank_tx in sorted(bank_txs, key=lambda t: (t.tx_time, t.tx_uid)):
        bank_dt = _parse_dt(bank_tx)
        bank_date = bank_dt.date()
        b_text = _bank_text(bank_tx)
        bank_has_gateway = any(k in b_text for k in gateway_keywords)

        candidates: list[tuple[tuple[int, int, float], Transaction]] = []
        for wallet_tx in wallet_txs:
            if wallet_tx.tx_uid in used_wallet_uids:
                continue
            if wallet_tx.amount_cents != bank_tx.amount_cents:
                continue
            if not _directions_compatible(bank_tx.direction, wallet_tx.direction):
                continue

            wallet_dt = wallet_dt_cache[wallet_tx.tx_uid]
            day_delta = (bank_date - wallet_dt.date()).days
            if day_delta < -before_days or day_delta > after_days:
                continue

            wallet_has_bank_card = any(
                hint in wallet_tx.payment_method for hint in _BANK_CARD_HINTS
            )
            if not (bank_has_gateway or wallet_has_bank_card):
                continue

            affinity = _channel_affinity_score(b_text, wallet_tx.source)
            sec_diff = abs((bank_dt - wallet_dt).total_seconds())
            candidates.append(((affinity, abs(day_delta), sec_diff), wallet_tx))

        if not candidates:
            continue

        candidates.sort(key=lambda item: item[0])
        best_wallet = candidates[0][1]
        used_wallet_uids.add(best_wallet.tx_uid)
        bank_tx.is_duplicate = 1
        bank_tx.duplicate_of = best_wallet.tx_uid
        bank_tx.dedup_reason = (
            f"matched {best_wallet.source} "
            f"({best_wallet.tx_date} {best_wallet.counterparty})"
        )

    return transactions
