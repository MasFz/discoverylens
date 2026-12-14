"""Generic, deliberately limited spreadsheet profiling.

Every fact is computed from workbook cells and carries a stable identifier and
provenance. No column names or expected values are known to this module.

Assumptions (documented limitations):
- The first non-empty row of each sheet is the header.
- Numbers stored as text are treated as text.
- Large sheets are not rendered row by row; only their facts are available.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO

from openpyxl import load_workbook

from discoverylens.models import SheetFact, SheetProfile

SMALL_SHEET_MAX_ROWS = 50        # sheets up to this many data rows are rendered in full
CATEGORY_MAX_DISTINCT = 20       # text columns with at most this many distinct values get category counts
PATTERN_TOP_N = 5                # high-cardinality text columns get their most common value shapes


@dataclass(frozen=True)
class WorkbookProfile:
    sheets: list[SheetProfile]
    facts: list[SheetFact]
    text: str


def _is_missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def format_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def value_shape(value: str) -> str:
    """Generic shape of a text value: every digit becomes 9 (e.g. INV-2026-12345 -> INV-9999-99999)."""
    return re.sub(r"\d", "9", value.strip())


def _column_names(header: tuple) -> list[str]:
    names, seen = [], Counter()
    for j, raw in enumerate(header, start=1):
        name = format_value(raw) or f"Column {j}"
        seen[name] += 1
        names.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return names


def _number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else float(value)


class _FactBuilder:
    def __init__(self, document_id: str, sheet_index: int, sheet: str):
        self.document_id, self.sheet_index, self.sheet = document_id, sheet_index, sheet
        self.facts: list[SheetFact] = []

    def add(self, suffix: str, kind: str, value, rows_used: int, description: str,
            column: str | None = None, key: str | None = None) -> None:
        self.facts.append(SheetFact(
            id=f"{self.document_id}-S{self.sheet_index}-{suffix}",
            document_id=self.document_id, sheet=self.sheet, column=column, kind=kind,
            key=key, value=value, rows_used=rows_used, description=description,
        ))


def _profile_column(fb: _FactBuilder, j: int, name: str, values: list, small_sheet: bool) -> None:
    present = [v for v in values if not _is_missing(v)]
    missing = len(values) - len(present)
    where = f"column '{name}' of sheet '{fb.sheet}'"
    c = f"C{j}"
    if missing:
        fb.add(f"{c}-MISSING", "missing_count", missing, len(values),
               f"Number of empty cells in {where}", column=name)
    if not present:
        return

    if all(_is_number(v) for v in present):
        n = len(present)
        total = sum(present)
        fb.add(f"{c}-COUNT", "non_empty_count", n, n, f"Number of non-empty numeric values in {where}", column=name)
        fb.add(f"{c}-SUM", "sum", _number(total), n, f"Sum of {n} values in {where}", column=name)
        fb.add(f"{c}-MEAN", "mean", total / n, n, f"Mean of {n} values in {where}", column=name)
        fb.add(f"{c}-MIN", "min", _number(min(present)), n, f"Minimum of {where}", column=name)
        fb.add(f"{c}-MAX", "max", _number(max(present)), n, f"Maximum of {where}", column=name)
        return

    dates = [_as_date(v) for v in present]
    if all(d is not None for d in dates):
        n = len(dates)
        fb.add(f"{c}-DMIN", "date_min", min(dates).isoformat(), n, f"Earliest date in {where}", column=name)
        fb.add(f"{c}-DMAX", "date_max", max(dates).isoformat(), n, f"Latest date in {where}", column=name)
        months = Counter(d.strftime("%Y-%m") for d in dates)
        for month in sorted(months):
            fb.add(f"{c}-M{month.replace('-', '')}", "month_count", months[month], n,
                   f"Rows with {name} in {month} in sheet '{fb.sheet}'", column=name, key=month)
        fb.add(f"{c}-MONTHLY-MEAN", "mean_rows_per_month", n / len(months), n,
               f"Mean rows per calendar month by {name} in sheet '{fb.sheet}', over the "
               f"{len(months)} months present in the data ({min(months)} to {max(months)}); "
               "months with no rows are not counted", column=name)
        return

    texts = [format_value(v) for v in present]
    counts = Counter(texts)
    if len(counts) <= CATEGORY_MAX_DISTINCT and len(counts) < len(texts):
        for k, value in enumerate(sorted(counts), start=1):
            fb.add(f"{c}-V{k}", "category_count", counts[value], len(texts),
                   f"Rows where {name} = '{value}' in sheet '{fb.sheet}'", column=name, key=value)
        return

    # Value shapes only help on large sheets (small sheets are rendered in full) and only
    # when shapes summarize the column, i.e. they at least halve the number of distinct values.
    shapes = Counter(value_shape(t) for t in texts)
    if small_sheet or len(shapes) > len(counts) / 2:
        return
    for k, (shape, count) in enumerate(sorted(shapes.items(), key=lambda kv: (-kv[1], kv[0]))[:PATTERN_TOP_N], start=1):
        fb.add(f"{c}-P{k}", "value_pattern", count, len(texts),
               f"Non-empty values in {where} with shape '{shape}' (digits shown as 9)",
               column=name, key=shape)


def profile_workbook(data: bytes, document_id: str) -> WorkbookProfile:
    """Profile an XLSX workbook given its raw bytes. Raises on unreadable files."""
    wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    sheets: list[SheetProfile] = []
    facts: list[SheetFact] = []
    lines: list[str] = []
    try:
        for i, ws in enumerate(wb.worksheets, start=1):
            raw = [(r_idx, row) for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1)
                   if row and not all(_is_missing(v) for v in row)]
            fb = _FactBuilder(document_id, i, ws.title)
            if not raw:
                sheets.append(SheetProfile(name=ws.title, index=i, row_count=0, columns=[], fully_extracted=True))
                lines.append(f"## Sheet '{ws.title}': empty")
                continue
            header_row, header = raw[0]
            columns = _column_names(header)
            data_rows = [(r_idx, list(row) + [None] * (len(columns) - len(row))) for r_idx, row in raw[1:]]
            fb.add("ROWS", "row_count", len(data_rows), len(data_rows),
                   f"Number of non-empty data rows in sheet '{ws.title}' (header excluded)")
            small = len(data_rows) <= SMALL_SHEET_MAX_ROWS
            for j, name in enumerate(columns, start=1):
                _profile_column(fb, j, name, [row[j - 1] for _, row in data_rows], small)
            sheets.append(SheetProfile(name=ws.title, index=i, row_count=len(data_rows),
                                       columns=columns, fully_extracted=small))
            facts.extend(fb.facts)

            lines.append(f"## Sheet '{ws.title}': {len(data_rows)} data rows; columns: {', '.join(columns)}")
            if small:
                for r_idx, row in data_rows:
                    cells = " | ".join(f"{col}: {format_value(v)}" for col, v in zip(columns, row)
                                       if not _is_missing(v))
                    lines.append(f"[{ws.title}] row {r_idx}: {cells}")
            else:
                lines.append(f"(Large sheet: rows are not shown; use the computed facts for sheet '{ws.title}'.)")
            lines.append("")
    finally:
        wb.close()
    return WorkbookProfile(sheets=sheets, facts=facts, text="\n".join(lines).strip() + "\n")
