"""Parsers for WeChat Pay, Alipay, and generic Chinese bank CSV/XLSX/ZIP bills."""

from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import io
from pathlib import Path
import re
from typing import Iterable, Optional
import zipfile

from openpyxl import load_workbook

from .models import Transaction, build_tx_uid

SKIP_STATUSES = {"已关闭", "交易关闭", "等待付款", "支付失败"}

BANK_NAME_PATTERNS: list[tuple[tuple[str, ...], str]] = [
    (("招商银行", "招行", "cmb"), "cmb"),
    (("工商银行", "工行", "icbc"), "icbc"),
    (("建设银行", "建行", "ccb"), "ccb"),
    (("农业银行", "农行", "abc"), "abc"),
    (("中国银行", "中行", "boc"), "boc"),
    (("交通银行", "交行", "bocom"), "bocom"),
    (("中信银行", "中信", "citic"), "citic"),
    (("平安银行", "平安", "pingan"), "pingan"),
    (("浦发银行", "浦发", "spdb"), "spdb"),
    (("兴业银行", "兴业", "cib"), "cib"),
    (("广发银行", "广发", "cgb"), "cgb"),
    (("民生银行", "民生", "cmbc"), "cmbc"),
    (("光大银行", "光大", "ceb"), "ceb"),
    (("邮储银行", "邮政储蓄", "psbc"), "psbc"),
]


def read_text_with_fallback(raw_bytes: bytes) -> str:
    """Decode raw CSV bytes across UTF-8 BOM, GB18030, GBK, and UTF-8."""
    for encoding in ("utf-8-sig", "gb18030", "gbk", "utf-8"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _clean_cell(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    text = str(val).replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_signed_cents(val: object) -> int:
    """Parse an amount string or number into signed integer cents."""
    text = _clean_cell(val)
    if not text or text in {"-", "--", "/"}:
        return 0
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()
    text = text.replace("¥", "").replace("￥", "").replace(",", "").replace("元", "").strip()
    if text.startswith("-"):
        negative = True
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"无法解析金额: {val!r}") from exc
    cents = int((dec * 100).quantize(Decimal("1")))
    return -abs(cents) if negative else cents


def parse_amount_cents(val: object) -> int:
    """Parse an amount into non-negative integer cents."""
    return abs(parse_signed_cents(val))


def normalize_datetime(date_val: object, time_val: object = "") -> tuple[str, str]:
    """Normalize date/time inputs into (YYYY-MM-DD HH:MM:SS, YYYY-MM-DD)."""
    if isinstance(date_val, datetime):
        dt = date_val
        return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")
    if isinstance(date_val, date):
        d_str = date_val.strftime("%Y-%m-%d")
        t_str = _clean_cell(time_val)
        if t_str:
            return normalize_datetime(f"{d_str} {t_str}")
        return f"{d_str} 00:00:00", d_str

    d_text = _clean_cell(date_val)
    t_text = _clean_cell(time_val)
    combined = f"{d_text} {t_text}".strip() if t_text else d_text
    combined = combined.replace("/", "-")

    if re.fullmatch(r"\d{8}", combined):
        dt = datetime.strptime(combined, "%Y%m%d")
        return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")
    if re.fullmatch(r"\d{8}\s+\d{6}", combined):
        dt = datetime.strptime(combined, "%Y%m%d %H%M%S")
        return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y-%m-%d %H%M%S",
    ):
        try:
            dt = datetime.strptime(combined, fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")
        except ValueError:
            continue

    match = re.search(r"(\d{4}-\d{1,2}-\d{1,2})(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?", combined)
    if match:
        date_part = match.group(1)
        time_part = match.group(2) or "00:00:00"
        if len(time_part.split(":")) == 2:
            time_part += ":00"
        y, m, d = [int(x) for x in date_part.split("-")]
        hh, mm, ss = [int(x) for x in time_part.split(":")]
        dt = datetime(y, m, d, hh, mm, ss)
        return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d")

    raise ValueError(f"无法解析日期时间: {date_val!r} {time_val!r}")


def _rows_from_csv_bytes(raw_bytes: bytes) -> list[list[str]]:
    text = read_text_with_fallback(raw_bytes)
    reader = csv.reader(io.StringIO(text))
    return [[_clean_cell(cell) for cell in row] for row in reader]


def _rows_from_xlsx_bytes(raw_bytes: bytes) -> list[list[str]]:
    wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        sheet = wb.active
        if sheet is None or sheet.max_row == 0:
            for ws in wb.worksheets:
                if ws.max_row:
                    sheet = ws
                    break
        if sheet is None:
            return []
        rows: list[list[str]] = []
        for row in sheet.iter_rows(values_only=True):
            rows.append([_clean_cell(cell) for cell in row])
        return rows
    finally:
        wb.close()


def _find_header_index(rows: list[list[str]], predicate, limit: int = 40) -> int:
    for idx, row in enumerate(rows[:limit]):
        non_empty = {cell for cell in row if cell}
        if non_empty and predicate(non_empty):
            return idx
    return -1


def _row_to_dict(headers: list[str], row: list[str]) -> dict[str, str]:
    data: dict[str, str] = {}
    for idx, col_name in enumerate(headers):
        if not col_name:
            continue
        data[col_name] = row[idx] if idx < len(row) else ""
    return data


def _first_present(record: dict[str, str], candidates: Iterable[str]) -> str:
    for key in candidates:
        if key in record and record[key]:
            return record[key]
    return ""


def _should_skip_status(status: str) -> bool:
    return status.strip() in SKIP_STATUSES


def parse_wechat(rows: list[list[str]], source_file: str) -> list[Transaction]:
    """Parse WeChat Pay CSV/XLSX bill rows into normalized Transactions."""
    header_idx = _find_header_index(
        rows, lambda cols: {"交易时间", "交易类型", "收/支"}.issubset(cols)
    )
    if header_idx < 0:
        raise ValueError("未找到微信账单表头（需包含：交易时间、交易类型、收/支）")

    headers = rows[header_idx]
    transactions: list[Transaction] = []
    for row in rows[header_idx + 1 :]:
        if not any(row):
            continue
        rec = _row_to_dict(headers, row)
        tx_time_raw = rec.get("交易时间", "")
        if not tx_time_raw or tx_time_raw.startswith("-"):
            continue
        status = rec.get("当前状态", "")
        if _should_skip_status(status):
            continue

        tx_type = rec.get("交易类型", "")
        io_flag = rec.get("收/支", "")
        amount_raw = _first_present(rec, ("金额(元)", "金额（元）", "金额"))
        if not amount_raw:
            continue

        if io_flag in {"中性交易", "/", ""}:
            direction = "transfer"
        elif io_flag == "收入" and ("退款" in tx_type or "退款" in status or "退还" in status):
            direction = "refund"
        elif io_flag == "支出":
            direction = "expense"
        elif io_flag == "收入":
            direction = "income"
        else:
            direction = "transfer"

        tx_time, tx_date = normalize_datetime(tx_time_raw)
        amount_cents = parse_amount_cents(amount_raw)
        counterparty = rec.get("交易对方", "")
        item = rec.get("商品", "")
        payment_method = rec.get("支付方式", "")
        trade_no = rec.get("交易单号", "")
        merchant_no = rec.get("商户单号", "")
        note = rec.get("备注", "")

        tx_uid = build_tx_uid(
            "wechat",
            trade_no,
            tx_time,
            direction,
            amount_cents,
            counterparty,
            item,
            payment_method,
        )
        transactions.append(
            Transaction(
                tx_uid=tx_uid,
                source="wechat",
                tx_time=tx_time,
                tx_date=tx_date,
                direction=direction,
                amount_cents=amount_cents,
                counterparty=counterparty,
                item=item,
                raw_category=tx_type,
                payment_method=payment_method,
                status=status,
                trade_no=trade_no,
                merchant_no=merchant_no,
                note=note,
                source_file=source_file,
            )
        )
    return transactions


def parse_alipay(rows: list[list[str]], source_file: str) -> list[Transaction]:
    """Parse Alipay App or legacy web CSV/XLSX bill rows into normalized Transactions."""
    header_idx = _find_header_index(
        rows,
        lambda cols: {"交易时间", "交易分类", "收/支"}.issubset(cols)
        or {"交易号", "交易创建时间"}.issubset(cols),
    )
    if header_idx < 0:
        raise ValueError("未找到支付宝账单表头")

    headers = rows[header_idx]
    transactions: list[Transaction] = []
    for row in rows[header_idx + 1 :]:
        if not any(row):
            continue
        rec = _row_to_dict(headers, row)
        tx_time_raw = _first_present(rec, ("交易时间", "付款时间", "交易创建时间"))
        if not tx_time_raw or tx_time_raw.startswith("-"):
            continue

        status = rec.get("交易状态", "")
        if _should_skip_status(status):
            continue

        raw_cat = _first_present(rec, ("交易分类", "类型"))
        io_flag = rec.get("收/支", "")
        item = _first_present(rec, ("商品说明", "商品名称"))
        amount_raw = _first_present(rec, ("金额", "金额（元）", "金额(元)"))
        if not amount_raw:
            continue

        if io_flag in {"不计收支", "/", ""}:
            direction = "transfer"
        elif "退款" in status or "退款" in raw_cat or (io_flag == "收入" and "退款" in item):
            direction = "refund"
        elif io_flag == "支出":
            direction = "expense"
        elif io_flag == "收入":
            direction = "income"
        else:
            direction = "transfer"

        tx_time, tx_date = normalize_datetime(tx_time_raw)
        amount_cents = parse_amount_cents(amount_raw)
        counterparty = rec.get("交易对方", "")
        payment_method = _first_present(rec, ("收/付款方式", "资金状态"))
        trade_no = _first_present(rec, ("交易订单号", "交易号"))
        merchant_no = rec.get("商家订单号", "")
        note = rec.get("备注", "")

        tx_uid = build_tx_uid(
            "alipay",
            trade_no,
            tx_time,
            direction,
            amount_cents,
            counterparty,
            item,
            payment_method,
        )
        transactions.append(
            Transaction(
                tx_uid=tx_uid,
                source="alipay",
                tx_time=tx_time,
                tx_date=tx_date,
                direction=direction,
                amount_cents=amount_cents,
                counterparty=counterparty,
                item=item,
                raw_category=raw_cat,
                payment_method=payment_method,
                status=status,
                trade_no=trade_no,
                merchant_no=merchant_no,
                note=note,
                source_file=source_file,
            )
        )
    return transactions


def _infer_bank_label(
    rows: list[list[str]], source_file: str, bank_name: Optional[str] = None
) -> str:
    if bank_name:
        cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]", "", bank_name.strip()).lower()
        for keywords, slug in BANK_NAME_PATTERNS:
            if any(k.lower() in cleaned for k in keywords):
                return slug
        return cleaned or "generic"

    meta_text = " ".join(" ".join(r) for r in rows[:15]) + " " + Path(source_file).name
    meta_lower = meta_text.lower()
    for keywords, slug in BANK_NAME_PATTERNS:
        if any(k.lower() in meta_lower for k in keywords):
            return slug
    return "generic"


_BANK_DATE_COLS = ("交易时间", "记账时间", "交易日期", "记账日期", "入账日期", "日期")
_BANK_TIME_ONLY_COLS = ("交易时间", "记账时间")
_BANK_SINGLE_AMOUNT_COLS = ("交易金额", "发生额", "金额", "记账金额", "交易金额(人民币)", "金额(元)")
_BANK_EXPENSE_COLS = ("支出", "支出金额", "借方发生额", "借方金额", "支出(元)")
_BANK_INCOME_COLS = ("收入", "收入金额", "贷方发生额", "贷方金额", "收入(元)")
_BANK_FLAG_COLS = ("借贷标志", "收支标志", "交易方向", "借/贷")


def parse_bank(
    rows: list[list[str]], source_file: str, bank_name: Optional[str] = None
) -> list[Transaction]:
    """Parse generic Chinese bank CSV/XLSX statements (single or dual amount columns)."""

    def _is_bank_header(cols: set[str]) -> bool:
        has_date = any(c in cols for c in _BANK_DATE_COLS)
        has_amt = any(
            c in cols
            for c in (_BANK_SINGLE_AMOUNT_COLS + _BANK_EXPENSE_COLS + _BANK_INCOME_COLS)
        )
        return has_date and has_amt

    header_idx = _find_header_index(rows, _is_bank_header, limit=30)
    if header_idx < 0:
        raise ValueError("未找到银行账单表头（需包含日期列和金额/借贷发生额列）")

    bank_label = _infer_bank_label(rows, source_file, bank_name)
    source = f"bank:{bank_label}"
    headers = rows[header_idx]
    header_set = {h for h in headers if h}

    has_dual_cols = any(c in header_set for c in _BANK_EXPENSE_COLS) or any(
        c in header_set for c in _BANK_INCOME_COLS
    )

    transactions: list[Transaction] = []
    for row in rows[header_idx + 1 :]:
        if not any(row):
            continue
        rec = _row_to_dict(headers, row)

        date_raw = _first_present(rec, ("交易日期", "记账日期", "入账日期", "日期", "交易时间", "记账时间"))
        if not date_raw or date_raw.startswith("-"):
            continue
        time_raw = ""
        if "交易日期" in rec and "交易时间" in rec and rec["交易时间"] != date_raw:
            time_raw = rec["交易时间"]

        try:
            tx_time, tx_date = normalize_datetime(date_raw, time_raw)
        except ValueError:
            continue

        direction = ""
        amount_cents = 0
        if has_dual_cols:
            exp_raw = _first_present(rec, _BANK_EXPENSE_COLS)
            inc_raw = _first_present(rec, _BANK_INCOME_COLS)
            exp_cents = parse_amount_cents(exp_raw) if exp_raw else 0
            inc_cents = parse_amount_cents(inc_raw) if inc_raw else 0
            if exp_cents > 0:
                direction = "expense"
                amount_cents = exp_cents
            elif inc_cents > 0:
                direction = "income"
                amount_cents = inc_cents
            else:
                continue
        else:
            amt_raw = _first_present(rec, _BANK_SINGLE_AMOUNT_COLS)
            if not amt_raw:
                continue
            signed_cents = parse_signed_cents(amt_raw)
            if signed_cents == 0:
                continue
            flag = _first_present(rec, _BANK_FLAG_COLS)
            if flag in {"借", "支出", "出", "D", "Debit"}:
                direction = "expense"
            elif flag in {"贷", "收入", "入", "C", "Credit"}:
                direction = "income"
            else:
                direction = "expense" if signed_cents < 0 else "income"
            amount_cents = abs(signed_cents)

        counterparty = _first_present(rec, ("交易对方", "对方户名", "商户名称", "交易摘要", "摘要"))
        item = _first_present(rec, ("交易摘要", "摘要", "交易附言", "附言", "交易类型", "备注"))
        raw_category = _first_present(rec, ("交易类型", "业务类型", "交易渠道", "交易场所"))
        payment_method = _first_present(rec, ("卡号", "账号", "交易卡号", "卡末四位")) or bank_label.upper()
        trade_no = _first_present(rec, ("流水号", "交易流水号", "交易单号", "凭证号"))
        note = _first_present(rec, ("备注", "附言", "交易附言"))
        status = _first_present(rec, ("交易状态", "状态")) or "成功"

        if direction == "income" and any(k in f"{counterparty} {item}" for k in ("退款", "退货")):
            direction = "refund"

        tx_uid = build_tx_uid(
            source,
            trade_no,
            tx_time,
            direction,
            amount_cents,
            counterparty,
            item,
            payment_method,
        )
        transactions.append(
            Transaction(
                tx_uid=tx_uid,
                source=source,
                tx_time=tx_time,
                tx_date=tx_date,
                direction=direction,
                amount_cents=amount_cents,
                counterparty=counterparty,
                item=item,
                raw_category=raw_category,
                payment_method=payment_method,
                status=status,
                trade_no=trade_no,
                merchant_no="",
                note=note,
                source_file=source_file,
            )
        )
    return transactions


def _detect_and_parse_rows(
    rows: list[list[str]], source_file: str, bank_name: Optional[str] = None
) -> list[Transaction]:
    if not rows:
        raise ValueError(f"文件为空: {source_file}")

    if _find_header_index(
        rows, lambda cols: {"交易时间", "交易类型", "收/支"}.issubset(cols)
    ) >= 0:
        return parse_wechat(rows, source_file)

    if _find_header_index(
        rows,
        lambda cols: {"交易时间", "交易分类", "收/支"}.issubset(cols)
        or {"交易号", "交易创建时间"}.issubset(cols),
    ) >= 0:
        return parse_alipay(rows, source_file)

    try:
        return parse_bank(rows, source_file, bank_name=bank_name)
    except ValueError as exc:
        sample_lines = "\n".join(
            " | ".join(r) for r in rows[:10] if any(r)
        )
        raise ValueError(
            f"无法识别账单格式: {source_file}\n错误: {exc}\n前几行内容:\n{sample_lines}"
        ) from exc


def parse_file(
    path: Path, password: Optional[str] = None, bank_name: Optional[str] = None
) -> list[Transaction]:
    """Parse a single .csv, .xlsx, or .zip bill file into normalized Transactions."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        rows = _rows_from_csv_bytes(path.read_bytes())
        return _detect_and_parse_rows(rows, path.name, bank_name=bank_name)

    if suffix == ".xlsx":
        rows = _rows_from_xlsx_bytes(path.read_bytes())
        return _detect_and_parse_rows(rows, path.name, bank_name=bank_name)

    if suffix == ".zip":
        transactions: list[Transaction] = []
        pwd_bytes = password.encode("utf-8") if password else None
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir() or info.filename.startswith("__MACOSX"):
                    continue
                inner_suffix = Path(info.filename).suffix.lower()
                if inner_suffix not in {".csv", ".xlsx"}:
                    continue
                try:
                    raw = zf.read(info, pwd=pwd_bytes)
                except RuntimeError as exc:
                    raise ValueError(
                        f"解压 {path.name} 中的 {info.filename} 失败（请检查 --password 是否正确）: {exc}"
                    ) from exc
                rows = (
                    _rows_from_csv_bytes(raw)
                    if inner_suffix == ".csv"
                    else _rows_from_xlsx_bytes(raw)
                )
                transactions.extend(
                    _detect_and_parse_rows(
                        rows, f"{path.name}:{info.filename}", bank_name=bank_name
                    )
                )
        return transactions

    raise ValueError(f"不支持的文件类型: {path}")


def collect_bill_files(paths: Iterable[Path]) -> list[Path]:
    """Expand files and directories into sorted bill file paths."""
    collected: list[Path] = []
    supported = {".csv", ".xlsx", ".zip"}
    for item in paths:
        if item.is_dir():
            for child in sorted(item.rglob("*")):
                if child.is_file() and child.suffix.lower() in supported:
                    collected.append(child)
        elif item.is_file():
            if item.suffix.lower() in supported:
                collected.append(item)
            else:
                raise ValueError(f"不支持的文件类型: {item}")
        else:
            raise FileNotFoundError(f"路径不存在: {item}")
    return collected
