"""Sanitization helpers to redact sensitive personal info before sharing bills with AI."""

from __future__ import annotations

import copy
import re
from typing import Any

from .models import Transaction

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_CARD_LAST4_RE = re.compile(r"[（(]\d{4}[）)]")
_LONG_DIGITS_RE = re.compile(r"\d{6,}")
_CN_NAME_RE = re.compile(r"^[\u4e00-\u9fff]{2,4}$")

_PUBLIC_MERCHANT_HINTS = (
    "店",
    "公司",
    "银行",
    "科技",
    "超市",
    "咖啡",
    "出行",
    "外卖",
    "平台",
    "服务",
    "中心",
    "医院",
    "药房",
    "影城",
    "酒店",
    "地产",
    "物业",
    "电网",
    "水务",
    "燃气",
    "移动",
    "联通",
    "电信",
    "航空",
    "铁路",
    "地铁",
    "公交",
    "旗舰店",
    "便利",
    "餐",
    "馆",
    "mall",
    "store",
    "apple",
    "app",
    "pay",
    "alipay",
    "wechat",
)

_P2P_HINTS = ("红包", "转账", "好友", "房东", "个人")
_PERSONAL_RULE_CATEGORIES = {"家庭亲情", "社交人情"}


def _mask_sensitive_tokens(text: str) -> str:
    if not text:
        return text
    masked = _EMAIL_RE.sub("***@***", text)
    masked = _PHONE_RE.sub("1**********", masked)
    masked = _CARD_LAST4_RE.sub("(****)", masked)
    masked = _LONG_DIGITS_RE.sub("****", masked)
    return masked


def _is_public_merchant(name: str, rules: dict[str, Any]) -> bool:
    lowered = name.strip().lower()
    if not lowered:
        return True
    if any(hint in lowered for hint in _PUBLIC_MERCHANT_HINTS):
        return True

    for kw in rules.get("transfer_keywords", []):
        if kw.lower() in lowered:
            return True
    for kw in rules.get("gateway_keywords", []):
        if kw.lower() in lowered:
            return True
    for cat_name, keywords in rules.get("categories", {}).items():
        if cat_name in _PERSONAL_RULE_CATEGORIES:
            continue
        for kw in keywords:
            if kw.lower() in lowered:
                return True
    return False


def _should_anonymize_counterparty(tx: Transaction, rules: dict[str, Any]) -> bool:
    cp = tx.counterparty.strip()
    if not cp:
        return False
    family_kws = rules.get("categories", {}).get("家庭亲情", [])
    if tx.category in {"家庭亲情", "家庭亲情入账"} or any(
        kw.lower() in cp.lower() for kw in family_kws
    ):
        return True
    if _is_public_merchant(cp, rules):
        return False

    combined = f"{tx.raw_category} {tx.item} {cp}"
    if tx.direction in {"income", "deposit_refund", "transfer"}:
        return True
    if any(hint in combined for hint in _P2P_HINTS):
        return True
    if _CN_NAME_RE.fullmatch(cp):
        return True
    return False


def _alias_for_index(idx: int) -> str:
    if idx < 26:
        return f"个人{chr(ord('A') + idx)}"
    return f"个人{idx + 1}"


def sanitize_transactions(
    transactions: list[Transaction], rules: dict[str, Any]
) -> list[Transaction]:
    """Return deep-copied transactions with PII, card digits, IDs, and personal names masked."""
    alias_map: dict[str, str] = {}
    sanitized_list: list[Transaction] = []

    for tx in transactions:
        stx = copy.copy(tx)
        raw_cp = stx.counterparty.strip()

        if _should_anonymize_counterparty(stx, rules):
            if raw_cp not in alias_map:
                alias_map[raw_cp] = _alias_for_index(len(alias_map))
            alias = alias_map[raw_cp]
            stx.counterparty = alias
            if raw_cp in stx.item:
                stx.item = stx.item.replace(raw_cp, alias)
            if raw_cp in stx.note:
                stx.note = stx.note.replace(raw_cp, alias)
            if raw_cp in stx.dedup_reason:
                stx.dedup_reason = stx.dedup_reason.replace(raw_cp, alias)

        for orig, alias in alias_map.items():
            if orig in stx.dedup_reason:
                stx.dedup_reason = stx.dedup_reason.replace(orig, alias)

        stx.trade_no = ""
        stx.merchant_no = ""
        stx.source_file = stx.source
        stx.counterparty = _mask_sensitive_tokens(stx.counterparty)
        stx.item = _mask_sensitive_tokens(stx.item)
        stx.payment_method = _mask_sensitive_tokens(stx.payment_method)
        stx.note = _mask_sensitive_tokens(stx.note)
        stx.dedup_reason = _mask_sensitive_tokens(stx.dedup_reason)
        sanitized_list.append(stx)

    return sanitized_list
