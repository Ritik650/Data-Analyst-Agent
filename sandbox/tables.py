"""Find the data table in an uploaded Excel workbook.

Reading a workbook with pandas' defaults (first sheet, header on row 1) breaks on files
people build by hand: many open with a README or notes sheet, put a title and a blank
row above the header, and end a table with a "Total" row. This module reads every sheet,
finds where each one's table starts and ends, and picks the sheet to analyse.

A table runs from its header row down to the first empty row and across to the first
empty column: the same block Excel selects with Ctrl+A, so notes beside it are left out.
Trailing "Total" rows are dropped so totals are not counted twice.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pandas as pd

EXCEL_SUFFIXES = (".xlsx", ".xls")
HEADER_SCAN_ROWS = 15          # look for the header row among a sheet's first rows
LOOKAHEAD_ROWS = 5             # a column empty in the header and the rows below ends a table
_TOTAL_RE = re.compile(r"^\s*(grand\s+)?totals?\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "the", "and", "for", "are", "was", "were", "what", "which", "who", "how", "why", "when",
    "does", "did", "this", "that", "these", "those", "with", "from", "into", "per", "each",
    "its", "their", "there", "have", "has", "had", "show", "give", "list", "most", "more",
    "less", "than", "all", "any", "data", "dataset", "file", "sheet", "table", "column",
    "columns", "value", "values", "main", "between", "about", "should", "could", "would",
}


class TableError(ValueError):
    """No usable table in the workbook, or the requested sheet doesn't exist."""


@dataclass
class Table:
    df: pd.DataFrame        # header applied; only the table's own rows
    sheet: str
    header_row: int         # 1-based row number of the header in the sheet
    dropped_totals: int = 0

    @property
    def size(self) -> int:
        return len(self.df) * len(self.df.columns)


@dataclass
class Workbook:
    sheet_names: list[str]
    tables: list[Table] = field(default_factory=list)   # sheets that hold a table, in order

    def get(self, name: str) -> Table:
        """The table on sheet ``name`` (case-insensitive)."""
        wanted = name.strip().lower()
        match = next((s for s in self.sheet_names if s.strip().lower() == wanted), None)
        if match is None:
            raise TableError(f"There is no sheet named {name!r}. "
                             f"Sheets in this workbook: {', '.join(self.sheet_names)}.")
        table = next((t for t in self.tables if t.sheet == match), None)
        if table is None:
            raise TableError(f"Sheet {match!r} has no table with a header row and data below it.")
        return table


def is_blank(value) -> bool:
    """An empty cell: None, NaN/NaT/NA, or whitespace-only text."""
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _span(raw: pd.DataFrame, i: int) -> tuple[int, int] | None:
    """Columns [start, end) of the block that starts at row ``i``'s first filled cell.

    The block ends at the first column that is empty in row ``i`` and in the rows just
    below it, as Excel's current region does, so notes beside a table are left out.
    """
    row = list(raw.iloc[i])
    start = next((j for j, v in enumerate(row) if not is_blank(v)), None)
    if start is None:
        return None
    below = raw.iloc[i + 1: i + 1 + LOOKAHEAD_ROWS]
    end = start
    while end < len(row) and not (is_blank(row[end])
                                  and all(is_blank(v) for v in below.iloc[:, end])):
        end += 1
    return start, end


def _find_header(raw: pd.DataFrame) -> tuple[int, int, int] | None:
    """(row, first column, end column) of the table's header row, or None if there's no table.

    The header is the first row that fills most of the widest block's cells and holds only
    text, with data below it. Title and note rows above it fill only a cell or two.
    """
    rows = []
    for i in range(min(len(raw) - 1, HEADER_SCAN_ROWS)):   # a header needs a row below it
        span = _span(raw, i)
        if span is not None:
            cells = [v for v in raw.iloc[i, span[0]:span[1]] if not is_blank(v)]
            rows.append((i, span, cells))
    widest = max((len(cells) for _, _, cells in rows), default=0)
    if widest < 2:
        return None
    candidates = [r for r in rows if len(r[2]) >= max(2, 0.6 * widest)]
    for i, (start, end), cells in candidates:
        if all(isinstance(v, str) for v in cells):
            return i, start, end
    # No all-text row (headers such as years): fall back to the first full-width row.
    i, (start, end), _ = candidates[0]
    return i, start, end


def _unique(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for name in names:
        if name in seen:
            seen[name] += 1
            out.append(f"{name}.{seen[name]}")
        else:
            seen[name] = 0
            out.append(name)
    return out


def extract_table(raw: pd.DataFrame, sheet: str) -> Table | None:
    """The table on one sheet (read with header=None, dtype=object), or None."""
    raw = raw.reset_index(drop=True)
    found = _find_header(raw)
    if found is None:
        return None
    h, start, end = found
    block = raw.iloc[:, start:end]
    body = block.iloc[h + 1:]
    blank_rows = body.apply(lambda row: all(is_blank(v) for v in row), axis=1)
    if blank_rows.any():
        body = body.loc[: blank_rows.idxmax() - 1]   # the table ends at the first empty row
    if body.empty:
        return None

    header = list(block.iloc[h])
    keep, names = [], []
    for pos, name in enumerate(header):
        column = body.iloc[:, pos]
        if is_blank(name) and all(is_blank(v) for v in column):
            continue
        keep.append(pos)
        names.append(f"column_{start + pos + 1}" if is_blank(name) else str(name).strip())
    df = body.iloc[:, keep].copy()
    df.columns = _unique(names)

    dropped = 0
    while len(df):
        first = next((v for v in df.iloc[-1] if not is_blank(v)), None)
        if not (isinstance(first, str) and _TOTAL_RE.match(first)):
            break
        df = df.iloc[:-1]
        dropped += 1
    if df.empty:
        return None
    df = df.reset_index(drop=True).infer_objects()
    return Table(df=df, sheet=sheet, header_row=h + 1, dropped_totals=dropped)


def read_workbook(path: str | Path) -> Workbook:
    sheets = pd.read_excel(path, sheet_name=None, header=None, dtype=object)
    book = Workbook(sheet_names=list(sheets))
    for name, raw in sheets.items():
        table = extract_table(raw, name)
        if table is not None:
            book.tables.append(table)
    return book


def _words(text: str) -> set[str]:
    words = (w[:-1] if len(w) > 3 and w.endswith("s") else w
             for w in _WORD_RE.findall(str(text).lower()))
    return {w for w in words if len(w) >= 3} - _STOPWORDS


def relevance(question: str, table: Table) -> int:
    """How many of the question's words appear in the sheet's name or column names."""
    vocabulary = _words(table.sheet) | _words(" ".join(map(str, table.df.columns)))
    return len(_words(question) & vocabulary)


def pick_table(book: Workbook, question: str = "",
               accept: Callable[[Table], bool] | None = None) -> Table:
    """The sheet whose name and columns best match the question; ties go to the larger table."""
    tables = [t for t in book.tables if accept is None or accept(t)]
    if not tables:
        raise TableError(f"None of the sheets in this workbook has a table with a header row "
                         f"and data below it. Sheets: {', '.join(book.sheet_names)}.")
    return max(tables, key=lambda t: (relevance(question, t), t.size))


def load_excel_table(path: str | Path, *, sheet: str | None = None, question: str = "",
                     accept: Callable[[Table], bool] | None = None) -> Table:
    """Read a workbook and return the table to analyse: ``sheet`` if given, else the best match."""
    book = read_workbook(path)
    if sheet and sheet.strip():
        return book.get(sheet)
    return pick_table(book, question, accept)
