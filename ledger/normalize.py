"""Load a ledger file and normalise it to four columns: date, vendor, category, amount.

Common header variants are accepted (payee/merchant for vendor, account for category,
debit for amount, ...). Rows whose date or amount can't be read are skipped and
reported, never silently dropped. In an Excel workbook the ledger can be on any sheet,
below a title: the sheet with the four columns is found automatically.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from sandbox import tables

COLUMN_ALIASES = {
    "date": ("date", "transaction_date", "txn_date", "posting_date", "posted_date"),
    "vendor": ("vendor", "payee", "merchant", "supplier", "vendor_name"),
    "category": ("category", "account", "expense_category", "expense_account"),
    "amount": ("amount", "debit", "total", "amount_paid"),
}

# ISO first; ambiguous dd/mm vs mm/dd dates are read day-first.
DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y",
                "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%Y-%m-%d %H:%M:%S")

_AMOUNT_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


class LedgerError(ValueError):
    """The file can't be used as a ledger (missing columns, no valid rows, ...)."""


@dataclass
class Ledger:
    df: pd.DataFrame                      # date (datetime64), vendor, category, amount (float, 2 dp)
    source_rows: int
    skipped: list[dict] = field(default_factory=list)   # [{"row": 5, "reason": "..."}]
    sheet: str | None = None              # the workbook sheet read (None for CSV)

    @property
    def months(self) -> list[str]:
        return sorted(self.df["date"].dt.strftime("%Y-%m").unique().tolist())

    def write_clean_csv(self, path: Path) -> None:
        out = self.df.copy()
        out["date"] = out["date"].dt.strftime("%Y-%m-%d")
        out["amount"] = out["amount"].map(lambda v: f"{v:.2f}")
        out.to_csv(path, index=False)


def _key(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", str(name).strip().lower())


def map_columns(columns) -> dict:
    """{canonical name: original header}. Raises LedgerError listing what's missing."""
    keyed = {_key(c): c for c in columns}
    mapping, missing = {}, []
    for canonical, aliases in COLUMN_ALIASES.items():
        found = next((keyed[a] for a in aliases if a in keyed), None)
        if found is None:
            missing.append(canonical)
        else:
            mapping[canonical] = found
    if missing:
        raise LedgerError(
            f"Ledger is missing column(s): {', '.join(missing)}. "
            f"Expected date, vendor, category, amount (found: {', '.join(map(str, columns))})."
        )
    return mapping


def parse_date(value) -> datetime | None:
    text = str(value or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_amount(value) -> float | None:
    """1234.5, "1,234.50", "Rs 1,234.50", "-120", "(120.00)" (accounting negative)."""
    text = str(value or "").strip()
    match = _AMOUNT_RE.search(text)
    if not match:
        return None
    amount = float(match.group().replace(",", ""))
    negative = text.startswith("-") or text.startswith("(") or "-" in text[: match.start()]
    return round(-amount if negative else amount, 2)


NOT_A_LEDGER = ("The monthly expense report needs one row per expense, with date, vendor, "
                "category and amount columns. To analyse other data, use “Ask a question” instead.")


def _cell_text(value) -> str:
    return "" if tables.is_blank(value) else str(value).strip()


def _read_excel_ledger(path: Path, sheet: str | None) -> tables.Table:
    book = tables.read_workbook(path)
    if sheet and sheet.strip():
        table = book.get(sheet)
    else:
        usable = [t for t in book.tables if _maps(t.df.columns)]
        if usable:
            return max(usable, key=lambda t: t.size)
        if len(book.tables) != 1:
            raise LedgerError(f"No sheet in this workbook ({', '.join(book.sheet_names)}) "
                              f"lists individual expenses. {NOT_A_LEDGER}")
        table = book.tables[0]
    try:
        map_columns(table.df.columns)
    except LedgerError as exc:
        raise LedgerError(f"Sheet {table.sheet!r}: {exc} {NOT_A_LEDGER}") from None
    return table


def _maps(columns) -> bool:
    try:
        map_columns(columns)
        return True
    except LedgerError:
        return False


def load_ledger(path: str | Path, sheet: str | None = None) -> Ledger:
    """Load a CSV or Excel ledger. ``sheet`` picks a workbook sheet; by default it's found."""
    path = Path(path)
    sheet_used = None
    if path.suffix.lower() in tables.EXCEL_SUFFIXES:
        try:
            table = _read_excel_ledger(path, sheet)
        except tables.TableError as exc:
            raise LedgerError(str(exc)) from None
        raw = table.df.apply(lambda col: col.map(_cell_text))
        sheet_used, first_row = table.sheet, table.header_row + 1
    else:
        raw = pd.read_csv(path, dtype=str, keep_default_na=False)
        first_row = 2  # line 1 is the header
    cols = map_columns(raw.columns)

    rows, skipped = [], []
    for line_no, record in enumerate(raw.to_dict("records"), start=first_row):
        date = parse_date(record[cols["date"]])
        amount = parse_amount(record[cols["amount"]])
        if date is None or amount is None:
            what = "date" if date is None else "amount"
            skipped.append({"row": line_no, "reason": f"unreadable {what}: {record[cols[what]]!r}"})
            continue
        rows.append({
            "date": date,
            "vendor": str(record[cols["vendor"]]).strip() or "Unknown vendor",
            "category": str(record[cols["category"]]).strip() or "Uncategorised",
            "amount": amount,
        })

    if not rows:
        raise LedgerError("No usable rows: every row had an unreadable date or amount.")
    df = pd.DataFrame(rows).sort_values("date", kind="stable").reset_index(drop=True)
    df["date"] = pd.to_datetime(df["date"])
    return Ledger(df=df, source_rows=len(raw), skipped=skipped, sheet=sheet_used)
