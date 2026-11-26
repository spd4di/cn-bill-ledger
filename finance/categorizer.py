"""Rule-based categorization, local overrides, transfer-refund pairing, and 1.5w income rule."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from .models import Transaction


def _merge_unique_list(primary: list[str], secondary: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for item in (*primary, *secondary):
        if item not in seen:
            seen.add(item)
            merged.append(item)
    return merged


def load_rules(rules_path: Path) -> dict[str, Any]:
    """Load categorization and dedup rules from JSON, merging sibling rules.local.json if present."""
    base: dict[str, Any] = json.loads(rules_path.read_text(encoding="utf-8"))
    local_path = rules_path.parent / "rules.local.json"
    if not local_path.exists():
        return base

    local_data: dict[str, Any] = json.loads(local_path.read_text(encoding="utf-8"))

    base_cats: dict[str, list[str]] = base.get("categories", {})
    local_cats: dict[str, list[str]] = local_data.get("categories", {})
    merged_cats: dict[str, list[str]] = {}
    for cat_name, local_kws in local_cats.items():
        merged_cats[cat_name] = _merge_unique_list(local_kws, base_cats.get(cat_name, []))
    for cat_name, base_kws in base_cats.items():
        if cat_name not in merged_cats:
            merged_cats[cat_name] = list(base_kws)
    base["categories"] = merged_cats

    for list_key in ("transfer_keywords", "gateway_keywords"):
        if list_key in local_data:
            base[list_key] = _merge_unique_list(
                local_data[list_key], base.get(list_key, [])
            )

    if "refund_offset_categories" in local_data:
        base_offsets: dict[str, list[str]] = base.get("refund_offset_categories", {})
        merged_offsets = {k: list(v) for k, v in base_offsets.items()}
        for cat_name, kws in local_data["refund_offset_categories"].items():
            merged_offsets[cat_name] = _merge_unique_list(
                kws, merged_offsets.get(cat_name, [])
            )
        base["refund_offset_categories"] = merged_offsets

    if "income_rules" in local_data:
        merged_income = dict(base.get("income_rules", {}))
        merged_income.update(local_data["income_rules"])
        base["income_rules"] = merged_income

    return base


def _match_text(tx: Transaction) -> str:
    return " ".join(
        part for part in (tx.counterparty, tx.item, tx.raw_category, tx.note) if part
    ).lower()


def categorize_transaction(tx: Transaction, rules: dict[str, Any]) -> Transaction:
    """Apply transfer detection, refund offsets, 1.5w income rule, and keyword matching."""
    text = _match_text(tx)
    transfer_keywords = [k.lower() for k in rules.get("transfer_keywords", [])]
    categories: dict[str, list[str]] = rules.get("categories", {})
    refund_offsets: dict[str, list[str]] = rules.get("refund_offset_categories", {})

    income_rules = rules.get("income_rules", {})
    min_income_cents = int(round(float(income_rules.get("min_income_yuan", 15000)) * 100))
    deposit_keywords = [k.lower() for k in income_rules.get("deposit_refund_keywords", [])]
    always_income_keywords = [
        k.lower() for k in income_rules.get("always_income_keywords", [])
    ]
    below_dir = income_rules.get("below_threshold_direction", "deposit_refund")
    below_cat = income_rules.get("below_threshold_category", "押金/小额退回")

    if tx.direction == "transfer":
        tx.category = "内部流转"
        return tx

    if tx.direction in {"expense", "income", "deposit_refund"} and any(
        k in text for k in transfer_keywords
    ):
        tx.direction = "transfer"
        tx.category = "内部流转"
        return tx

    if tx.direction in {"income", "deposit_refund", "refund"}:
        for cat_name, kws in refund_offsets.items():
            if any(k.lower() in text for k in kws):
                tx.direction = "refund"
                tx.category = cat_name
                return tx

    if tx.direction in {"income", "deposit_refund"}:
        if any(k in text for k in deposit_keywords):
            tx.direction = "deposit_refund"
            tx.category = "押金退回"
            return tx

        if any(k in text for k in always_income_keywords) or tx.amount_cents >= min_income_cents:
            tx.direction = "income"
            tx.category = "工资/主收入"
            return tx

        tx.direction = below_dir
        family_kws = [k.lower() for k in categories.get("家庭亲情", [])]
        if family_kws and any(k in text for k in family_kws):
            tx.category = "家庭亲情入账"
        else:
            tx.category = below_cat
        return tx

    if tx.direction == "refund":
        if any(k in text for k in deposit_keywords):
            tx.direction = "deposit_refund"
            tx.category = "押金退回"
            return tx
        for cat_name, keywords in categories.items():
            if cat_name == "其他收入":
                continue
            if any(k.lower() in text for k in keywords):
                tx.category = cat_name
                return tx
        tx.category = "其他退款"
        return tx

    for cat_name, keywords in categories.items():
        if cat_name == "其他收入":
            continue
        if any(k.lower() in text for k in keywords):
            tx.category = cat_name
            return tx

    tx.category = "待分类"
    return tx


def _align_refund_categories(transactions: list[Transaction]) -> None:
    """Pair transfer/order refunds with their original refunded expense so categories align."""
    refunded_expenses = [
        tx for tx in transactions if tx.direction == "expense" and "退" in tx.status
    ]
    if not refunded_expenses:
        return

    dt_cache = {
        tx.tx_uid: datetime.strptime(tx.tx_time, "%Y-%m-%d %H:%M:%S")
        for tx in transactions
    }
    used_exp_uids: set[str] = set()

    refunds = sorted(
        (tx for tx in transactions if tx.direction == "refund"),
        key=lambda t: (t.tx_time, t.tx_uid),
    )
    for ref in refunds:
        ref_dt = dt_cache[ref.tx_uid]
        ref_is_transfer = "转账" in f"{ref.item} {ref.raw_category}"
        candidates: list[tuple[tuple[int, float], Transaction]] = []

        for exp in refunded_expenses:
            if exp.tx_uid in used_exp_uids:
                continue
            if exp.source != ref.source or exp.amount_cents != ref.amount_cents:
                continue
            delta = ref_dt - dt_cache[exp.tx_uid]
            if not (0 <= delta.days <= 7):
                continue

            same_cp = bool(exp.counterparty) and exp.counterparty == ref.counterparty
            exp_is_transfer = "转账" in f"{exp.item} {exp.raw_category}"
            if not (same_cp or (ref_is_transfer and exp_is_transfer)):
                continue

            candidates.append(((0 if same_cp else 1, delta.total_seconds()), exp))

        if not candidates:
            continue

        candidates.sort(key=lambda item: item[0])
        best_exp = candidates[0][1]
        used_exp_uids.add(best_exp.tx_uid)
        ref.category = best_exp.category


def categorize_all(transactions: list[Transaction], rules: dict[str, Any]) -> list[Transaction]:
    """Categorize a list of transactions in-place and align transfer refund categories."""
    for tx in transactions:
        categorize_transaction(tx, rules)
    _align_refund_categories(transactions)
    return transactions
