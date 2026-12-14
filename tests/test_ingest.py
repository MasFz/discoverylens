from discoverylens.ingest import load_directory, load_documents
from tests.conftest import TERAVALE_DOCS, workbook_bytes


def test_text_and_markdown_share_loader_and_get_sequential_ids():
    docs, issues = load_documents([("a.md", b"# Title\nHello"), ("b.txt", b"plain text"),
                                   ("c.markdown", b"more")])
    assert issues == []
    assert [d.id for d in docs] == ["D01", "D02", "D03"]
    assert all(d.kind == "text" for d in docs)


def test_bom_and_windows_newlines_are_normalized():
    docs, _ = load_documents([("a.txt", "﻿line one\r\nline two".encode())])
    assert docs[0].text == "line one\nline two"


def test_unsupported_empty_and_unreadable_files_become_issues_without_stopping():
    docs, issues = load_documents([
        ("notes.pdf", b"%PDF"),
        ("empty.txt", b""),
        ("blank.md", b"   \n  "),
        ("binary.txt", b"\xff\xfe\x00bad"),
        ("broken.xlsx", b"not a zip"),
        ("good.txt", b"real content"),
    ])
    reasons = {i.filename: i.reason for i in issues}
    assert reasons == {"notes.pdf": "UNSUPPORTED_FORMAT", "empty.txt": "EMPTY", "blank.md": "EMPTY",
                       "binary.txt": "UNREADABLE", "broken.xlsx": "UNREADABLE"}
    assert [d.filename for d in docs] == ["good.txt"]
    assert docs[0].id == "D01"  # IDs are only assigned to accepted documents


def test_workbook_without_data_rows_is_empty():
    _, issues = load_documents([("x.xlsx", workbook_bytes({"S": [["Only", "Header"]]}))])
    assert issues[0].reason == "EMPTY"


def test_ground_truth_style_files_are_not_loaded():
    docs, issues = load_documents([("ground_truth.yaml", b"answers: 1"), ("x.json", b"{}")])
    assert docs == []
    assert {i.reason for i in issues} == {"UNSUPPORTED_FORMAT"}


def test_development_scenario_loads_completely():
    docs, issues = load_directory(TERAVALE_DOCS)
    assert issues == []
    assert len(docs) == 8
    assert sorted(d.kind for d in docs).count("spreadsheet") == 2
