"""Load uploaded files into SourceDocuments.

Uploaded contents are untrusted data. Unsupported, empty, or unreadable files are
reported as LoadIssues and never stop the run. Document IDs are assigned here, in
the order files are supplied.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from discoverylens.models import LoadIssue, SourceDocument
from discoverylens.profile import profile_workbook

TEXT_EXTENSIONS = {".txt", ".md", ".markdown"}
SHEET_EXTENSIONS = {".xlsx"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | SHEET_EXTENSIONS


def _load_text(doc_id: str, filename: str, data: bytes) -> SourceDocument | LoadIssue:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return LoadIssue(filename=filename, reason="UNREADABLE", detail=f"Not valid UTF-8 text: {exc.reason}")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return LoadIssue(filename=filename, reason="EMPTY", detail="The file contains no text.")
    return SourceDocument(id=doc_id, filename=filename, kind="text", text=text)


def _load_spreadsheet(doc_id: str, filename: str, data: bytes) -> SourceDocument | LoadIssue:
    try:
        profile = profile_workbook(data, doc_id)
    except Exception as exc:  # untrusted input boundary: any parser failure becomes a LoadIssue
        return LoadIssue(filename=filename, reason="UNREADABLE", detail=f"Could not read workbook: {type(exc).__name__}")
    if not any(s.row_count for s in profile.sheets):
        return LoadIssue(filename=filename, reason="EMPTY", detail="The workbook has no data rows.")
    return SourceDocument(id=doc_id, filename=filename, kind="spreadsheet", text=profile.text,
                          sheets=profile.sheets, facts=profile.facts)


def load_documents(files: Iterable[tuple[str, bytes]]) -> tuple[list[SourceDocument], list[LoadIssue]]:
    """Load (filename, bytes) pairs. Accepted documents get IDs D01, D02, ... in input order."""
    documents: list[SourceDocument] = []
    issues: list[LoadIssue] = []
    for filename, data in files:
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            issues.append(LoadIssue(filename=filename, reason="UNSUPPORTED_FORMAT",
                                    detail=f"Supported formats: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"))
            continue
        if not data:
            issues.append(LoadIssue(filename=filename, reason="EMPTY", detail="The file is empty."))
            continue
        doc_id = f"D{len(documents) + 1:02d}"
        loader = _load_text if suffix in TEXT_EXTENSIONS else _load_spreadsheet
        result = loader(doc_id, filename, data)
        (documents if isinstance(result, SourceDocument) else issues).append(result)
    return documents, issues


def load_directory(directory: Path) -> tuple[list[SourceDocument], list[LoadIssue]]:
    """Load every non-hidden file in a directory, sorted by name (not recursive)."""
    files = sorted(p for p in Path(directory).iterdir() if p.is_file() and not p.name.startswith("."))
    return load_documents((p.name, p.read_bytes()) for p in files)
