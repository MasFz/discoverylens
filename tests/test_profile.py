from datetime import date, datetime

from openpyxl import load_workbook

from discoverylens.profile import SMALL_SHEET_MAX_ROWS, profile_workbook, value_shape
from tests.conftest import TERAVALE_DOCS, workbook_bytes


def facts_by_id(profile):
    return {f.id: f for f in profile.facts}


def test_numeric_facts_ignore_missing_values_and_report_them():
    data = workbook_bytes({"Data": [["Minutes", "ID"], [4, "a"], [None, "b"], [6, "c"], ["", "d"], [8, "e"],
                                    [None, None]]})  # the fully blank last row is not a data row
    f = facts_by_id(profile_workbook(data, "D01"))
    assert f["D01-S1-ROWS"].value == 5
    assert f["D01-S1-C1-MISSING"].value == 2
    assert f["D01-S1-C1-COUNT"].value == 3
    assert f["D01-S1-C1-SUM"].value == 18
    assert f["D01-S1-C1-MEAN"].value == 6.0
    assert (f["D01-S1-C1-MIN"].value, f["D01-S1-C1-MAX"].value) == (4, 8)


def test_booleans_are_not_treated_as_numbers():
    data = workbook_bytes({"S": [["Flag"], [True], [False], [True]]})
    kinds = {f.kind for f in profile_workbook(data, "D01").facts}
    assert "mean" not in kinds and "category_count" in kinds


def test_category_counts_for_low_cardinality_text():
    data = workbook_bytes({"S": [["Plant"], ["A"], ["B"], ["A"], ["A"]]})
    cats = {f.key: f.value for f in profile_workbook(data, "D01").facts if f.kind == "category_count"}
    assert cats == {"A": 3, "B": 1}


def test_monthly_counts_and_mean_over_months_present():
    rows = [["When"]] + [[datetime(2026, 7, d)] for d in (1, 2, 3)] + [[date(2026, 9, 5)]]
    f = facts_by_id(profile_workbook(workbook_bytes({"S": rows}), "D01"))
    assert f["D01-S1-C1-M202607"].value == 3
    assert f["D01-S1-C1-M202609"].value == 1
    assert f["D01-S1-C1-MONTHLY-MEAN"].value == 2.0  # 4 rows over the 2 months present
    assert "months with no rows are not counted" in f["D01-S1-C1-MONTHLY-MEAN"].description
    assert f["D01-S1-C1-DMIN"].value == "2026-07-01"


def test_small_sheets_are_rendered_in_full_and_large_sheets_are_not():
    small = [["Field", "Value"], ["Definition", "A defined thing"], ["Note", "ignore me"]]
    large = [["ID"]] + [[f"X-{i}"] for i in range(SMALL_SHEET_MAX_ROWS + 1)]
    p = profile_workbook(workbook_bytes({"Small": small, "Large": large}), "D01")
    assert "[Small] row 2: Field: Definition | Value: A defined thing" in p.text
    assert "[Small] row 3: Field: Note | Value: ignore me" in p.text
    assert "X-0" not in p.text and "Large sheet" in p.text
    assert [s.fully_extracted for s in p.sheets] == [True, False]


def test_value_patterns_only_on_large_sheets_when_they_summarize():
    ids = [[f"INV-2026-{10000 + i}"] for i in range(60)] + [["CASH"]] * 5
    unique_names = [[f"Name {chr(65 + i % 26)}{i}"] for i in range(65)]
    p = profile_workbook(workbook_bytes({"Refs": [["Ref"]] + ids, "Names": [["Who"]] + unique_names}), "D01")
    patterns = {(f.sheet, f.key): f.value for f in p.facts if f.kind == "value_pattern"}
    assert patterns == {("Refs", "INV-9999-99999"): 60, ("Refs", "CASH"): 5}
    assert value_shape("PO-12 x") == "PO-99 x"


def test_duplicate_and_missing_headers_get_unique_names():
    p = profile_workbook(workbook_bytes({"S": [["A", "A", None], [1, 2, 3]]}), "D01")
    assert p.sheets[0].columns == ["A", "A (2)", "Column 3"]


def test_fact_ids_are_stable_across_runs():
    data = workbook_bytes({"S": [["Plant", "Minutes"], ["A", 3], ["B", 4], ["A", 5]]})
    assert [f.id for f in profile_workbook(data, "D07").facts] == [f.id for f in profile_workbook(data, "D07").facts]


def test_facts_on_real_workbook_match_an_independent_computation():
    path = TERAVALE_DOCS / "supplier_exceptions_sep_2026.xlsx"
    p = profile_workbook(path.read_bytes(), "D01")
    ws = load_workbook(path, read_only=True)["Exceptions"]
    rows = list(ws.iter_rows(values_only=True))
    header, body = rows[0], rows[1:]
    col = header.index("Resolution Days")
    plant = header.index("Plant")
    f = {(x.sheet, x.column, x.kind, x.key): x.value for x in p.facts}
    assert f[("Exceptions", None, "row_count", None)] == len(body)
    assert f[("Exceptions", "Resolution Days", "mean", None)] == sum(r[col] for r in body) / len(body)
    assert f[("Exceptions", "Plant", "category_count", "Plant 1")] == sum(r[plant] == "Plant 1" for r in body)
