#!/usr/bin/env python3
"""Personal finance CLI for importing, deduplicating, categorizing, and reporting bills."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from finance.categorizer import categorize_all, load_rules
from finance.db import (
    get_connection,
    load_all_transactions,
    save_dedup_and_categories,
    upsert_transactions,
)
from finance.dedup import run_cross_channel_dedup
from finance.parsers import collect_bill_files, parse_file
from finance.reporter import export_beancount, export_csv, generate_report
from finance.sanitizer import sanitize_transactions

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_RAW_DIR = BASE_DIR / "raw"
DEFAULT_DB = BASE_DIR / "data" / "ledger.db"
DEFAULT_RULES = BASE_DIR / "rules.json"
DEFAULT_REPORTS_DIR = BASE_DIR / "reports"
DEFAULT_SANITIZED_DIR = BASE_DIR / "sanitized"


def _refresh_ledger(db_path: Path, rules_path: Path) -> int:
    rules = load_rules(rules_path)
    with get_connection(db_path) as conn:
        all_txs = load_all_transactions(conn)
        categorize_all(all_txs, rules)
        run_cross_channel_dedup(all_txs, rules)
        save_dedup_and_categories(conn, all_txs)
    return len(all_txs)


def cmd_import(args: argparse.Namespace) -> int:
    files = collect_bill_files([Path(p) for p in args.paths])
    if not files:
        print("未找到任何 .csv / .xlsx / .zip 账单文件。", file=sys.stderr)
        return 1

    rules = load_rules(Path(args.rules))
    parsed_total = 0
    inserted_total = 0
    skipped_total = 0

    with get_connection(Path(args.db)) as conn:
        for file_path in files:
            txs = parse_file(file_path, password=args.password, bank_name=args.bank_name)
            categorize_all(txs, rules)
            inserted, skipped = upsert_transactions(conn, txs)
            parsed_total += len(txs)
            inserted_total += inserted
            skipped_total += skipped
            print(
                f"[导入] {file_path.name}: 解析 {len(txs)} 笔，"
                f"新增 {inserted} 笔，已存在跳过 {skipped} 笔"
            )

    total_in_db = _refresh_ledger(Path(args.db), Path(args.rules))
    print(
        f"\n完成：共解析 {parsed_total} 笔，新增 {inserted_total} 笔，"
        f"跳过重复导入 {skipped_total} 笔；账本现有 {total_in_db} 笔记录。"
    )
    return 0


def cmd_recategorize(args: argparse.Namespace) -> int:
    total = _refresh_ledger(Path(args.db), Path(args.rules))
    print(f"已完成 {total} 笔记录的重新分类与跨渠道去重。")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    with get_connection(Path(args.db)) as conn:
        txs = load_all_transactions(
            conn, month=args.month, date_from=args.date_from, date_to=args.date_to
        )
    if not txs:
        print("当前筛选条件下没有交易记录。")
        return 0

    title = f"消费统计报告（{args.month}）" if args.month else "消费统计报告"
    report_md = generate_report(txs, title=title)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        print(f"报告已写入: {out_path}")
    else:
        print(report_md)
    return 0


def cmd_export_csv(args: argparse.Namespace) -> int:
    with get_connection(Path(args.db)) as conn:
        txs = load_all_transactions(
            conn, month=args.month, date_from=args.date_from, date_to=args.date_to
        )
    count = export_csv(txs, Path(args.output), include_duplicates=args.include_duplicates)
    print(f"已导出 {count} 笔记录到 CSV: {args.output}")
    return 0


def cmd_export_beancount(args: argparse.Namespace) -> int:
    with get_connection(Path(args.db)) as conn:
        txs = load_all_transactions(
            conn, month=args.month, date_from=args.date_from, date_to=args.date_to
        )
    count = export_beancount(txs, Path(args.output))
    print(f"已导出 {count} 笔记录到 Beancount: {args.output}")
    return 0


def cmd_sanitize(args: argparse.Namespace) -> int:
    rules = load_rules(Path(args.rules))
    with get_connection(Path(args.db)) as conn:
        txs = load_all_transactions(
            conn, month=args.month, date_from=args.date_from, date_to=args.date_to
        )
    if not txs:
        print("当前筛选条件下没有交易记录。")
        return 0

    sanitized = sanitize_transactions(txs, rules)
    if args.month:
        prefix = args.month
        title = f"脱敏消费统计报告（{args.month}）"
    elif args.date_from or args.date_to:
        prefix = f"{args.date_from or 'start'}_to_{args.date_to or 'end'}"
        title = f"脱敏消费统计报告（{prefix}）"
    else:
        prefix = "all"
        title = "脱敏消费统计报告"

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{prefix}-sanitized.csv"
    md_path = out_dir / f"{prefix}-sanitized-report.md"

    count = export_csv(sanitized, csv_path, include_duplicates=False)
    md_path.write_text(generate_report(sanitized, title=title), encoding="utf-8")
    print(f"已生成脱敏文件（共 {count} 笔有效记录）：")
    print(f"  - 脱敏明细 CSV: {csv_path}")
    print(f"  - 脱敏统计报告: {md_path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """One-shot workflow: import bills, generate full report, and export sanitized files."""
    if not args.paths:
        DEFAULT_RAW_DIR.mkdir(parents=True, exist_ok=True)
    raw_paths = args.paths or [str(DEFAULT_RAW_DIR)]
    rc = cmd_import(
        argparse.Namespace(
            paths=raw_paths,
            db=args.db,
            rules=args.rules,
            password=args.password,
            bank_name=args.bank_name,
        )
    )
    if rc != 0:
        return rc

    prefix = args.month if args.month else "all"
    rc = cmd_report(
        argparse.Namespace(
            db=args.db,
            month=args.month,
            date_from=None,
            date_to=None,
            output=str(Path(args.reports_dir) / f"{prefix}.md"),
        )
    )
    if rc != 0:
        return rc

    return cmd_sanitize(
        argparse.Namespace(
            db=args.db,
            rules=args.rules,
            month=args.month,
            date_from=None,
            date_to=None,
            output_dir=args.sanitized_dir,
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="微信/支付宝/银行卡账单解析、去重、统计与记账 CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_imp = sub.add_parser("import", help="导入账单文件或目录 (.csv / .xlsx / .zip)")
    p_imp.add_argument("paths", nargs="+", help="账单文件或目录路径")
    p_imp.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_imp.add_argument("--rules", default=str(DEFAULT_RULES), help="分类规则 JSON 路径")
    p_imp.add_argument("--password", default=None, help="加密 zip 压缩包密码")
    p_imp.add_argument("--bank-name", default=None, help="手动指定银行名称（如 cmb / icbc）")
    p_imp.set_defaults(func=cmd_import)

    p_rep = sub.add_parser("report", help="生成消费统计报告")
    p_rep.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_rep.add_argument("--month", default=None, help="筛选月份，如 2026-11")
    p_rep.add_argument("--from", dest="date_from", default=None, help="起始日期 YYYY-MM-DD")
    p_rep.add_argument("--to", dest="date_to", default=None, help="结束日期 YYYY-MM-DD")
    p_rep.add_argument("--output", default=None, help="输出 Markdown 文件路径")
    p_rep.set_defaults(func=cmd_report)

    p_recat = sub.add_parser("recategorize", help="按最新 rules.json 重跑分类与去重")
    p_recat.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_recat.add_argument("--rules", default=str(DEFAULT_RULES), help="分类规则 JSON 路径")
    p_recat.set_defaults(func=cmd_recategorize)

    p_csv = sub.add_parser("export-csv", help="导出统一清洗后的 CSV")
    p_csv.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_csv.add_argument("--month", default=None, help="筛选月份，如 2026-11")
    p_csv.add_argument("--from", dest="date_from", default=None, help="起始日期 YYYY-MM-DD")
    p_csv.add_argument("--to", dest="date_to", default=None, help="结束日期 YYYY-MM-DD")
    p_csv.add_argument("--output", required=True, help="导出 CSV 文件路径")
    p_csv.add_argument(
        "--include-duplicates", action="store_true", help="是否包含跨渠道去重标记的记录"
    )
    p_csv.set_defaults(func=cmd_export_csv)

    p_bc = sub.add_parser("export-beancount", help="导出 Beancount 纯文本账本")
    p_bc.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_bc.add_argument("--month", default=None, help="筛选月份，如 2026-11")
    p_bc.add_argument("--from", dest="date_from", default=None, help="起始日期 YYYY-MM-DD")
    p_bc.add_argument("--to", dest="date_to", default=None, help="结束日期 YYYY-MM-DD")
    p_bc.add_argument("--output", required=True, help="导出 Beancount 文件路径")
    p_bc.set_defaults(func=cmd_export_beancount)

    p_san = sub.add_parser("sanitize", help="导出脱敏后的 CSV 与 Markdown 报告（可安全发给 AI 分析）")
    p_san.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_san.add_argument("--rules", default=str(DEFAULT_RULES), help="分类规则 JSON 路径")
    p_san.add_argument("--month", default=None, help="筛选月份，如 2026-11")
    p_san.add_argument("--from", dest="date_from", default=None, help="起始日期 YYYY-MM-DD")
    p_san.add_argument("--to", dest="date_to", default=None, help="结束日期 YYYY-MM-DD")
    p_san.add_argument("--output-dir", default=str(DEFAULT_SANITIZED_DIR), help="脱敏文件输出目录")
    p_san.set_defaults(func=cmd_sanitize)

    p_run = sub.add_parser("run", help="一键完成：导入账单 + 生成报告 + 导出脱敏文件")
    p_run.add_argument("paths", nargs="*", help="账单文件或目录路径（默认 ./raw/）")
    p_run.add_argument("--month", default=None, help="筛选月份，如 2026-11")
    p_run.add_argument("--password", default=None, help="加密 zip 压缩包密码")
    p_run.add_argument("--bank-name", default=None, help="手动指定银行名称（如 cmb / icbc）")
    p_run.add_argument("--db", default=str(DEFAULT_DB), help="SQLite 账本路径")
    p_run.add_argument("--rules", default=str(DEFAULT_RULES), help="分类规则 JSON 路径")
    p_run.add_argument("--reports-dir", default=str(DEFAULT_REPORTS_DIR), help="完整报告输出目录")
    p_run.add_argument("--sanitized-dir", default=str(DEFAULT_SANITIZED_DIR), help="脱敏文件输出目录")
    p_run.set_defaults(func=cmd_run)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
