"""End-to-end tests for personal finance parsing, deduplication, sanitization, and reporting."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from openpyxl import Workbook

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from finance.categorizer import categorize_all, load_rules  # noqa: E402
from finance.db import (  # noqa: E402
    get_connection,
    load_all_transactions,
    save_dedup_and_categories,
    upsert_transactions,
)
from finance.dedup import run_cross_channel_dedup  # noqa: E402
from finance.parsers import collect_bill_files, parse_file  # noqa: E402
from finance.reporter import export_beancount, export_csv, generate_report  # noqa: E402
from finance.sanitizer import sanitize_transactions  # noqa: E402


class TestPersonalFinancePipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = load_rules(ROOT_DIR / "rules.json")
        self.sample_dir = ROOT_DIR / "sample_data"

    def test_sample_data_end_to_end(self) -> None:
        files = collect_bill_files([self.sample_dir])
        self.assertEqual(len(files), 3)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ledger.db"
            with get_connection(db_path) as conn:
                parsed = []
                for f in files:
                    txs = parse_file(f)
                    parsed.extend(txs)
                categorize_all(parsed, self.rules)
                inserted, skipped = upsert_transactions(conn, parsed)
                self.assertEqual(inserted, 18)
                self.assertEqual(skipped, 0)

                # Idempotent re-import
                inserted2, skipped2 = upsert_transactions(conn, parsed)
                self.assertEqual(inserted2, 0)
                self.assertEqual(skipped2, 18)

                all_txs = load_all_transactions(conn)
                categorize_all(all_txs, self.rules)
                run_cross_channel_dedup(all_txs, self.rules)
                save_dedup_and_categories(conn, all_txs)

                final_txs = load_all_transactions(conn, month="2026-11")

            self.assertEqual(len(final_txs), 18)
            dups = [t for t in final_txs if t.is_duplicate == 1]
            self.assertEqual(len(dups), 2)
            self.assertEqual(sum(t.amount_cents for t in dups), 8090)

            effective = [t for t in final_txs if t.is_duplicate == 0]
            expenses = [t for t in effective if t.direction == "expense"]
            refunds = [t for t in effective if t.direction == "refund"]
            incomes = [t for t in effective if t.direction == "income"]
            deposit_refunds = [t for t in effective if t.direction == "deposit_refund"]
            transfers = [t for t in effective if t.direction == "transfer"]

            self.assertEqual(len(expenses), 9)
            self.assertEqual(len(refunds), 1)
            self.assertEqual(len(incomes), 1)
            self.assertEqual(len(deposit_refunds), 2)
            self.assertEqual(len(transfers), 3)

            gross_expense = sum(t.amount_cents for t in expenses)
            total_refund = sum(t.amount_cents for t in refunds)
            net_expense = gross_expense - total_refund
            total_income = sum(t.amount_cents for t in incomes)
            total_deposit_refund = sum(t.amount_cents for t in deposit_refunds)

            self.assertEqual(gross_expense, 406980)
            self.assertEqual(total_refund, 29900)
            self.assertEqual(net_expense, 377080)
            self.assertEqual(total_income, 1800000)
            self.assertEqual(total_deposit_refund, 370000)

            report = generate_report(final_txs, title="测试报告")
            self.assertIn("¥3,770.80", report)
            self.assertIn("¥18,000.00", report)
            self.assertIn("¥3,700.00", report)
            self.assertIn("押金退回 / 小额入账明细", report)
            self.assertIn("跨渠道去重审计", report)
            self.assertIn("某巷口小店", report)

            csv_out = Path(tmp) / "out.csv"
            bc_out = Path(tmp) / "out.beancount"
            self.assertEqual(export_csv(final_txs, csv_out), 16)
            self.assertEqual(export_beancount(final_txs, bc_out), 16)
            bc_text = bc_out.read_text("utf-8")
            self.assertIn('option "operating_currency" "CNY"', bc_text)
            self.assertIn("Assets:Deposits:Refundable", bc_text)

    def test_income_threshold_and_recategorize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "thresh.db"
            custom_rules_path = Path(tmp) / "rules_low.json"
            cli = str(ROOT_DIR / "finance_cli.py")

            subprocess.run(
                [sys.executable, cli, "import", str(self.sample_dir), "--db", str(db_path)],
                capture_output=True,
                text=True,
                check=True,
            )

            low_rules = copy.deepcopy(self.rules)
            low_rules["income_rules"]["min_income_yuan"] = 100
            custom_rules_path.write_text(
                json.dumps(low_rules, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            subprocess.run(
                [
                    sys.executable,
                    cli,
                    "recategorize",
                    "--db",
                    str(db_path),
                    "--rules",
                    str(custom_rules_path),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            with get_connection(db_path) as conn:
                txs = load_all_transactions(conn)

            by_trade = {t.trade_no: t for t in txs}
            # WX1006 (¥200 红包) becomes income when min_income_yuan=100
            self.assertEqual(by_trade["WX1006"].direction, "income")
            # CMB9006 (¥3500 房东李四退租押金) stays deposit_refund due to deposit keyword
            self.assertEqual(by_trade["CMB9006"].direction, "deposit_refund")
            self.assertEqual(by_trade["CMB9006"].category, "押金退回")

    def test_sanitize_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "san.db"
            san_dir = tmp_dir / "sanitized"
            cli = str(ROOT_DIR / "finance_cli.py")

            subprocess.run(
                [sys.executable, cli, "import", str(self.sample_dir), "--db", str(db_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            subprocess.run(
                [
                    sys.executable,
                    cli,
                    "sanitize",
                    "--db",
                    str(db_path),
                    "--month",
                    "2026-11",
                    "--output-dir",
                    str(san_dir),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            san_csv = san_dir / "2026-11-sanitized.csv"
            san_md = san_dir / "2026-11-sanitized-report.md"
            self.assertTrue(san_csv.exists())
            self.assertTrue(san_md.exists())

            csv_text = san_csv.read_text("utf-8-sig")
            md_text = san_md.read_text("utf-8")

            for combined in (csv_text, md_text):
                self.assertNotIn("张三", combined)
                self.assertNotIn("李四", combined)
                self.assertNotIn("WX1001", combined)
                self.assertNotIn("CMB9001", combined)
                self.assertNotIn("(1234)", combined)

            self.assertIn("(****)", csv_text)
            self.assertIn("个人A", csv_text)
            self.assertIn("个人B", csv_text)
            self.assertIn("瑞幸咖啡", csv_text)
            self.assertIn("美团外卖", csv_text)
            self.assertIn("滴滴出行", csv_text)

            self.assertIn("¥3,770.80", md_text)
            self.assertIn("¥18,000.00", md_text)
            self.assertIn("¥3,700.00", md_text)

    def test_local_rules_override_and_transfer_refund_pairing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            base_rules_path = tmp_dir / "rules.json"
            local_rules_path = tmp_dir / "rules.local.json"
            base_rules_path.write_text(
                (ROOT_DIR / "rules.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            local_rules_path.write_text(
                json.dumps({"categories": {"家庭亲情": ["某亲属"]}}, ensure_ascii=False),
                encoding="utf-8",
            )

            wechat_csv = tmp_dir / "wechat_family.csv"
            wechat_csv.write_text(
                "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注\n"
                "2026-10-10 18:04:53,转账,某亲属,转账备注:微信转账,支出,¥5000.00,零钱,对方已退还,WXF1,MF1,/\n"
                "2026-10-10 18:08:50,转账-退款,微信转账,转账备注:微信转账,收入,¥5000.00,零钱,已全额退款,WXF2,MF1,/\n"
                "2026-10-10 18:11:09,转账,某亲属,转账备注:微信转账,支出,¥3000.00,零钱,对方已收钱,WXF3,MF3,/\n"
                "2026-10-01 13:12:04,转账,某亲属,转账备注:微信转账,收入,¥1000.00,零钱,已存入零钱,WXF4,MF4,/\n",
                encoding="utf-8-sig",
            )

            merged_rules = load_rules(base_rules_path)
            txs = parse_file(wechat_csv)
            categorize_all(txs, merged_rules)

            by_no = {t.trade_no: t for t in txs}
            self.assertEqual(by_no["WXF1"].category, "家庭亲情")
            self.assertEqual(by_no["WXF2"].direction, "refund")
            self.assertEqual(by_no["WXF2"].category, "家庭亲情")
            self.assertEqual(by_no["WXF3"].category, "家庭亲情")
            self.assertEqual(by_no["WXF4"].direction, "deposit_refund")
            self.assertEqual(by_no["WXF4"].category, "家庭亲情入账")

            report = generate_report(txs, title="亲情分类测试")
            self.assertIn("| 家庭亲情 | 2 | ¥8,000.00 | ¥5,000.00 | ¥3,000.00 |", report)
            self.assertIn("家庭亲情入账", report)

            sanitized = sanitize_transactions(txs, merged_rules)
            san_report = generate_report(sanitized, title="脱敏亲情测试")
            self.assertNotIn("某亲属", san_report)
            self.assertIn("个人A", san_report)
            self.assertIn("家庭亲情", san_report)
            self.assertIn("家庭亲情入账", san_report)

    def test_cli_run_one_shot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "one_shot.db"
            reports_dir = tmp_dir / "reports"
            san_dir = tmp_dir / "sanitized"
            cli = str(ROOT_DIR / "finance_cli.py")

            res = subprocess.run(
                [
                    sys.executable,
                    cli,
                    "run",
                    str(self.sample_dir),
                    "--db",
                    str(db_path),
                    "--reports-dir",
                    str(reports_dir),
                    "--sanitized-dir",
                    str(san_dir),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("新增 18 笔", res.stdout)
            self.assertTrue((reports_dir / "all.md").exists())
            self.assertTrue((san_dir / "all-sanitized-report.md").exists())
            self.assertTrue((san_dir / "all-sanitized.csv").exists())
            self.assertIn("¥3,770.80", (san_dir / "all-sanitized-report.md").read_text("utf-8"))

    def test_xlsx_and_zip_and_dual_column_bank(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            wb = Workbook()
            ws = wb.active
            ws.append(["微信支付账单明细"])
            ws.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
            ws.append(["2026-11-21 12:00:00", "商户消费", "星巴克", "拿铁", "支出", "¥35.00", "零钱", "支付成功", "WX9001", "M9001", ""])
            xlsx_path = tmp_dir / "wechat.xlsx"
            wb.save(xlsx_path)

            xlsx_txs = parse_file(xlsx_path)
            self.assertEqual(len(xlsx_txs), 1)
            self.assertEqual(xlsx_txs[0].source, "wechat")
            self.assertEqual(xlsx_txs[0].amount_cents, 3500)

            csv_content = (
                "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注\n"
                "2026-11-22 09:30:00,商户消费,地铁出行,乘车码,支出,¥4.00,零钱,支付成功,WX9002,M9002,\n"
            ).encode("utf-8-sig")
            zip_path = tmp_dir / "wechat_archive.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("wechat_inner.csv", csv_content)
            zip_txs = parse_file(zip_path)
            self.assertEqual(len(zip_txs), 1)
            self.assertEqual(zip_txs[0].amount_cents, 400)

            bank_csv = tmp_dir / "icbc_dual.csv"
            bank_text = (
                "工商银行账户明细\n"
                "交易日期,交易时间,支出金额,收入金额,对方户名,交易摘要,流水号\n"
                "2026/11/23,13:00:00,128.50,,某电商平台,网购日用品,ICBC01\n"
                "2026/11/24,09:00:00,,500.00,公司财务,差旅报销,ICBC02\n"
            )
            bank_csv.write_bytes(bank_text.encode("gb18030"))
            bank_txs = parse_file(bank_csv)
            self.assertEqual(len(bank_txs), 2)
            self.assertEqual(bank_txs[0].source, "bank:icbc")
            self.assertEqual(bank_txs[0].direction, "expense")
            self.assertEqual(bank_txs[0].amount_cents, 12850)
            self.assertEqual(bank_txs[1].direction, "income")
            self.assertEqual(bank_txs[1].amount_cents, 50000)

    def test_cli_import_report_recategorize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.db"
            out_md = Path(tmp) / "report.md"
            cli = str(ROOT_DIR / "finance_cli.py")

            res1 = subprocess.run(
                [sys.executable, cli, "import", str(self.sample_dir), "--db", str(db_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("新增 18 笔", res1.stdout)

            res2 = subprocess.run(
                [sys.executable, cli, "recategorize", "--db", str(db_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("18 笔", res2.stdout)

            subprocess.run(
                [sys.executable, cli, "report", "--db", str(db_path), "--month", "2026-11", "--output", str(out_md)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertTrue(out_md.exists())
            self.assertIn("¥3,770.80", out_md.read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
