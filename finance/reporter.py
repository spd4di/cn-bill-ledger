"""Markdown report, CSV export, and Beancount export."""

from __future__ import annotations

from collections import defaultdict
import csv
from pathlib import Path

from .models import Transaction


def _fmt_yuan(cents: int) -> str:
    return f"¥{cents / 100:,.2f}"


def _ascii_bar(share: float, width: int = 20) -> str:
    filled = int(round(max(0.0, min(1.0, share)) * width))
    return "█" * filled + "░" * (width - filled)


def generate_report(transactions: list[Transaction], title: str = "消费统计报告") -> str:
    """Generate a structured Markdown expense & bookkeeping report."""
    effective = [tx for tx in transactions if tx.is_duplicate == 0]
    duplicates = [tx for tx in transactions if tx.is_duplicate == 1]

    expenses = [tx for tx in effective if tx.direction == "expense"]
    refunds = [tx for tx in effective if tx.direction == "refund"]
    incomes = [tx for tx in effective if tx.direction == "income"]
    deposit_refunds = [tx for tx in effective if tx.direction == "deposit_refund"]
    transfers = [tx for tx in effective if tx.direction == "transfer"]

    gross_expense = sum(tx.amount_cents for tx in expenses)
    total_refund = sum(tx.amount_cents for tx in refunds)
    net_expense = gross_expense - total_refund
    total_income = sum(tx.amount_cents for tx in incomes)
    net_savings = total_income - net_expense
    deposit_refund_total = sum(tx.amount_cents for tx in deposit_refunds)
    transfer_total = sum(tx.amount_cents for tx in transfers)
    dup_total = sum(tx.amount_cents for tx in duplicates)

    lines: list[str] = [f"# {title}", ""]

    if transactions:
        dates = sorted(tx.tx_date for tx in transactions)
        lines.append(f"- 统计区间：`{dates[0]}` 至 `{dates[-1]}`")
    lines.append(f"- 原始记录数：{len(transactions)} 笔（有效 {len(effective)} 笔，跨渠道去重 {len(duplicates)} 笔）")
    lines.append("")

    lines.extend(
        [
            "## 1. 收支总览",
            "",
            "| 指标 | 笔数 | 金额 |",
            "| :--- | ---: | ---: |",
            f"| 毛支出 | {len(expenses)} | {_fmt_yuan(gross_expense)} |",
            f"| 退款冲减 | {len(refunds)} | -{_fmt_yuan(total_refund)} |",
            f"| **净支出** | {len(expenses)} | **{_fmt_yuan(net_expense)}** |",
            f"| 总收入 | {len(incomes)} | {_fmt_yuan(total_income)} |",
            f"| 净结余（收入 - 净支出） | - | {_fmt_yuan(net_savings)} |",
            f"| 押金退回 / 小额入账（未计入收入） | {len(deposit_refunds)} | {_fmt_yuan(deposit_refund_total)} |",
            f"| 内部流转（已排除） | {len(transfers)} | {_fmt_yuan(transfer_total)} |",
            f"| 跨渠道去重（银行重复项） | {len(duplicates)} | {_fmt_yuan(dup_total)} |",
            "",
        ]
    )

    cat_stats: dict[str, dict[str, int]] = defaultdict(
        lambda: {"count": 0, "gross": 0, "refund": 0}
    )
    for tx in expenses:
        cat_stats[tx.category]["count"] += 1
        cat_stats[tx.category]["gross"] += tx.amount_cents
    for tx in refunds:
        cat_stats[tx.category]["refund"] += tx.amount_cents

    sorted_cats = sorted(
        cat_stats.items(),
        key=lambda kv: kv[1]["gross"] - kv[1]["refund"],
        reverse=True,
    )

    lines.extend(
        [
            "## 2. 分类支出明细",
            "",
            "| 分类 | 笔数 | 毛支出 | 退款 | 净支出 | 占比 | 分布 |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
        ]
    )
    denom = net_expense if net_expense > 0 else 1
    for cat, st in sorted_cats:
        net_c = st["gross"] - st["refund"]
        share = max(0.0, net_c / denom)
        lines.append(
            f"| {cat} | {st['count']} | {_fmt_yuan(st['gross'])} | "
            f"{_fmt_yuan(st['refund'])} | {_fmt_yuan(net_c)} | "
            f"{share * 100:.1f}% | `{_ascii_bar(share)}` |"
        )
    if not sorted_cats:
        lines.append("| （无支出记录） | 0 | ¥0.00 | ¥0.00 | ¥0.00 | 0.0% | `` |")
    lines.append("")

    channel_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "cents": 0})
    for tx in expenses:
        key = f"{tx.source} / {tx.payment_method or '未知'}"
        channel_stats[key]["count"] += 1
        channel_stats[key]["cents"] += tx.amount_cents

    lines.extend(
        [
            "## 3. 支付渠道与方式分布（毛支出）",
            "",
            "| 渠道 / 支付方式 | 笔数 | 金额 |",
            "| :--- | ---: | ---: |",
        ]
    )
    for ch, st in sorted(channel_stats.items(), key=lambda kv: kv[1]["cents"], reverse=True):
        lines.append(f"| {ch} | {st['count']} | {_fmt_yuan(st['cents'])} |")
    if not channel_stats:
        lines.append("| （无） | 0 | ¥0.00 |")
    lines.append("")

    top_expenses = sorted(expenses, key=lambda t: t.amount_cents, reverse=True)[:10]
    lines.extend(
        [
            "## 4. 单笔大额支出 Top 10",
            "",
            "| 日期 | 交易对方 | 商品/摘要 | 分类 | 金额 | 来源 |",
            "| :--- | :--- | :--- | :--- | ---: | :--- |",
        ]
    )
    for tx in top_expenses:
        lines.append(
            f"| {tx.tx_date} | {tx.counterparty or '-'} | {tx.item or '-'} | "
            f"{tx.category} | {_fmt_yuan(tx.amount_cents)} | {tx.source} |"
        )
    if not top_expenses:
        lines.append("| - | （无） | - | - | ¥0.00 | - |")
    lines.append("")

    cp_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "cents": 0})
    for tx in expenses:
        cp = tx.counterparty or tx.item or "未知商户"
        cp_stats[cp]["count"] += 1
        cp_stats[cp]["cents"] += tx.amount_cents

    top_freq = sorted(
        cp_stats.items(), key=lambda kv: (kv[1]["count"], kv[1]["cents"]), reverse=True
    )[:10]
    lines.extend(
        [
            "## 5. 高频交易商户 Top 10",
            "",
            "| 交易对方 | 笔数 | 累计支出 |",
            "| :--- | ---: | ---: |",
        ]
    )
    for cp, st in top_freq:
        lines.append(f"| {cp} | {st['count']} | {_fmt_yuan(st['cents'])} |")
    if not top_freq:
        lines.append("| （无） | 0 | ¥0.00 |")
    lines.append("")

    recurring_map: dict[tuple[str, int], list[Transaction]] = defaultdict(list)
    for tx in expenses:
        cp = tx.counterparty or tx.item
        if cp:
            recurring_map[(cp, tx.amount_cents)].append(tx)
    recurring = [
        (cp, amt, txs)
        for (cp, amt), txs in recurring_map.items()
        if len(txs) >= 2 or any(t.category == "订阅数码" for t in txs)
    ]
    recurring.sort(key=lambda item: (len(item[2]), item[1]), reverse=True)

    lines.extend(
        [
            "## 6. 疑似周期性 / 订阅扣费",
            "",
            "| 交易对方 | 单笔金额 | 出现次数 | 分类 |",
            "| :--- | ---: | ---: | :--- |",
        ]
    )
    for cp, amt, txs in recurring:
        lines.append(f"| {cp} | {_fmt_yuan(amt)} | {len(txs)} | {txs[0].category} |")
    if not recurring:
        lines.append("| （暂未发现周期性或订阅扣费） | - | 0 | - |")
    lines.append("")

    lines.extend(["## 7. 跨渠道去重审计", ""])
    if duplicates:
        lines.extend(
            [
                "| 银行日期 | 银行来源 | 银行摘要 | 金额 | 匹配结果 |",
                "| :--- | :--- | :--- | ---: | :--- |",
            ]
        )
        for tx in duplicates:
            lines.append(
                f"| {tx.tx_date} | {tx.source} | {tx.counterparty} {tx.item} | "
                f"{_fmt_yuan(tx.amount_cents)} | {tx.dedup_reason} |"
            )
    else:
        lines.append("本次统计区间内无跨渠道重复记录。")
    lines.append("")

    lines.extend(["## 8. 押金退回 / 小额入账明细", ""])
    if deposit_refunds:
        lines.extend(
            [
                "| 日期 | 交易对方 | 商品/摘要 | 分类 | 金额 | 来源 |",
                "| :--- | :--- | :--- | :--- | ---: | :--- |",
            ]
        )
        for tx in deposit_refunds:
            lines.append(
                f"| {tx.tx_date} | {tx.counterparty or '-'} | {tx.item or '-'} | "
                f"{tx.category} | {_fmt_yuan(tx.amount_cents)} | {tx.source} |"
            )
    else:
        lines.append("本次统计区间内无押金退回或低于阈值的小额入账。")
    lines.append("")

    uncategorized = [tx for tx in expenses if tx.category == "待分类"]
    lines.extend(["## 9. 待分类支出（可补充到 rules.json）", ""])
    if uncategorized:
        lines.extend(
            [
                "| 日期 | 交易对方 | 商品/摘要 | 金额 | 来源 |",
                "| :--- | :--- | :--- | ---: | :--- |",
            ]
        )
        for tx in uncategorized:
            lines.append(
                f"| {tx.tx_date} | {tx.counterparty or '-'} | {tx.item or '-'} | "
                f"{_fmt_yuan(tx.amount_cents)} | {tx.source} |"
            )
    else:
        lines.append("所有支出均已自动归类！")
    lines.append("")

    return "\n".join(lines)


def export_csv(
    transactions: list[Transaction], out_path: Path, include_duplicates: bool = False
) -> int:
    """Export normalized transactions to a UTF-8 BOM CSV file."""
    rows_to_write = (
        transactions
        if include_duplicates
        else [tx for tx in transactions if tx.is_duplicate == 0]
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "tx_date",
        "tx_time",
        "source",
        "direction",
        "category",
        "amount_yuan",
        "counterparty",
        "item",
        "payment_method",
        "status",
        "is_duplicate",
        "dedup_reason",
        "trade_no",
        "note",
        "source_file",
    ]
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for tx in rows_to_write:
            writer.writerow(
                {
                    "tx_date": tx.tx_date,
                    "tx_time": tx.tx_time,
                    "source": tx.source,
                    "direction": tx.direction,
                    "category": tx.category,
                    "amount_yuan": f"{tx.amount_cents / 100:.2f}",
                    "counterparty": tx.counterparty,
                    "item": tx.item,
                    "payment_method": tx.payment_method,
                    "status": tx.status,
                    "is_duplicate": tx.is_duplicate,
                    "dedup_reason": tx.dedup_reason,
                    "trade_no": tx.trade_no,
                    "note": tx.note,
                    "source_file": tx.source_file,
                }
            )
    return len(rows_to_write)


_CATEGORY_ACCOUNT_MAP = {
    "家庭亲情": "Expenses:Family",
    "游戏饰品": "Expenses:Gaming:Skins",
    "数码硬件": "Expenses:Electronics",
    "健身运动": "Expenses:Fitness",
    "餐饮美食": "Expenses:Food",
    "交通出行": "Expenses:Transport",
    "购物日用": "Expenses:Shopping",
    "住房水电": "Expenses:Housing",
    "通讯网络": "Expenses:Telecom",
    "订阅数码": "Expenses:Subscription",
    "医疗健康": "Expenses:Medical",
    "娱乐休闲": "Expenses:Entertainment",
    "教育学习": "Expenses:Education",
    "社交人情": "Expenses:Social",
    "宠物": "Expenses:Pets",
}


def _beancount_asset_account(tx: Transaction) -> str:
    pm = tx.payment_method
    if "信用卡" in pm or "花呗" in pm or "白条" in pm:
        return "Liabilities:CreditCard"
    if tx.source == "wechat":
        return "Assets:WeChat"
    if tx.source == "alipay":
        return "Assets:Alipay"
    if tx.source.startswith("bank:"):
        slug = tx.source.split(":", 1)[1].upper()
        return f"Assets:Bank:{slug}"
    return "Assets:Cash"


def _escape_bc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def export_beancount(transactions: list[Transaction], out_path: Path) -> int:
    """Export non-duplicate transactions into Beancount plain-text ledger entries."""
    effective = [tx for tx in transactions if tx.is_duplicate == 0]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '; Generated by personal-finance CLI',
        'option "operating_currency" "CNY"',
        "",
    ]
    for tx in effective:
        payee = _escape_bc(tx.counterparty or tx.source)
        narration = _escape_bc(tx.item or tx.raw_category or tx.category)
        asset_acc = _beancount_asset_account(tx)
        amt = f"{tx.amount_cents / 100:.2f} CNY"

        lines.append(f'{tx.tx_date} * "{payee}" "{narration}"')
        lines.append(f'  source: "{_escape_bc(tx.source)}"')
        if tx.direction == "expense":
            exp_acc = _CATEGORY_ACCOUNT_MAP.get(tx.category, "Expenses:Uncategorized")
            lines.append(f"  {exp_acc}  {amt}")
            lines.append(f"  {asset_acc}  -{amt}")
        elif tx.direction == "refund":
            exp_acc = _CATEGORY_ACCOUNT_MAP.get(tx.category, "Expenses:Uncategorized")
            lines.append(f"  {asset_acc}  {amt}")
            lines.append(f"  {exp_acc}  -{amt}")
        elif tx.direction == "income":
            lines.append(f"  {asset_acc}  {amt}")
            lines.append(f"  Income:General  -{amt}")
        elif tx.direction == "deposit_refund":
            lines.append(f"  {asset_acc}  {amt}")
            lines.append(f"  Assets:Deposits:Refundable  -{amt}")
        else:
            lines.append(f"  {asset_acc}  -{amt}")
            lines.append(f"  Assets:Transfers  {amt}")
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")
    return len(effective)
