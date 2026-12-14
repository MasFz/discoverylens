"""Verification tests use mocked structured LLM outputs (DocumentExtraction objects)."""

import pytest

from discoverylens.ingest import load_documents
from discoverylens.models import DocumentExtraction, ExtractedClaim, ExtractedMetric
from discoverylens.verify import locate_quote, normalize, numbers_in, verify_extractions
from tests.conftest import workbook_bytes

TEXT = """# Interview

**Q: How many?**

In September we had approximately 260 supplier exceptions.
Each one takes about 45 minutes. Two planners each spend about 16 hours at month-end.
Roughly 12% of invoices have a mismatch. We use a cost of about $48 per hour.
"""


@pytest.fixture
def docs():
    sheet = workbook_bytes({"Log": [["Minutes", "Plant"], [5, "A"], [7, "B"], [6, "A"]]})
    documents, issues = load_documents([("interview.md", TEXT.encode()), ("log.xlsx", sheet)])
    assert issues == []
    return documents


def metric(value, **kw):
    base = dict(value=value, precision="approximate", measure="count", unit="exceptions per month",
                period_reference="September 2026", scope="all", process="p", population="x")
    return ExtractedMetric(**{**base, **kw})


def run(docs, doc_id, *claims):
    return verify_extractions(docs, [DocumentExtraction(document_id=doc_id, claims=list(claims))])


def test_normalization_handles_case_whitespace_typography_and_markdown():
    assert normalize("  “Hello”\n  **World** — ok ") == '"hello" world - ok'


def test_location_comes_from_source_not_from_model(docs):
    location, original = locate_quote(docs[0].text, "approximately   260 SUPPLIER exceptions")
    assert original == "approximately 260 supplier exceptions"
    assert location.line_start == location.line_end == 5
    assert docs[0].text[location.char_start:location.char_end] == original


def test_quote_spanning_lines_reports_both_lines(docs):
    location, _ = locate_quote(docs[0].text, "260 supplier exceptions. Each one takes")
    assert (location.line_start, location.line_end) == (5, 6)


def test_markdown_markers_omitted_by_model_still_match(docs):
    result = run(docs, "D01", ExtractedClaim(kind="CONTEXT", claim="q", quote="Q: How many?"))
    assert result.rejected == [] and result.evidence[0].reference.quote == "Q: How many?"


def test_valid_text_metric_becomes_reported_evidence_with_code_assigned_ids(docs):
    result = run(docs, "D01", ExtractedClaim(kind="METRIC", claim="260 exceptions in September",
                                             quote="approximately 260 supplier exceptions", metric=metric(260)))
    assert result.rejected == []
    ev, m = result.evidence[0], result.metrics[0]
    assert (ev.id, m.id, m.evidence_id) == ("E001", "M001", "E001")
    assert ev.label == m.label == "REPORTED"
    assert ev.semantic_check == "NOT_PERFORMED"


@pytest.mark.parametrize("quote,reason", [
    ("approximately 300 supplier exceptions", "QUOTE_NOT_FOUND"),   # paraphrase / altered number
    ("We had around 260 exceptions", "QUOTE_NOT_FOUND"),
    ("260 supplie", "QUOTE_TOO_SHORT"),
])
def test_incorrect_quotes_are_rejected(docs, quote, reason):
    result = run(docs, "D01", ExtractedClaim(kind="PAIN", claim="c", quote=quote))
    assert result.evidence == [] and result.rejected[0].reason == reason


def test_value_must_be_stated_in_the_matched_quote(docs):
    result = run(docs, "D01", ExtractedClaim(kind="METRIC", claim="c",
                                             quote="approximately 260 supplier exceptions", metric=metric(250)))
    assert result.rejected[0].reason == "VALUE_NOT_IN_QUOTE"


@pytest.mark.parametrize("quote,value", [
    ("Two planners each spend about 16 hours", 2),
    ("Two planners each spend about 16 hours", 16),
    ("Roughly 12% of invoices have a mismatch", 0.12),
    ("Roughly 12% of invoices have a mismatch", 12),
    ("a cost of about $48 per hour", 48),
])
def test_number_formats_in_quotes(docs, quote, value):
    result = run(docs, "D01", ExtractedClaim(kind="METRIC", claim="c", quote=quote, metric=metric(value)))
    assert result.rejected == []


def test_numbers_in_parses_thousands_separators():
    assert 14000.0 in numbers_in("roughly 14,000 payments") and 1.5 in numbers_in("1.5 days")


@pytest.mark.parametrize("claim,reason", [
    (ExtractedClaim(kind="PAIN", claim="c"), "MISSING_REFERENCE"),
    (ExtractedClaim(kind="PAIN", claim="c", quote="approximately 260 supplier", fact_id="D02-S1-ROWS"),
     "AMBIGUOUS_REFERENCE"),
    (ExtractedClaim(kind="METRIC", claim="c", quote="approximately 260 supplier exceptions"), "MISSING_METRIC"),
    (ExtractedClaim(kind="METRIC", claim="c", quote="approximately 260 supplier exceptions",
                    metric=metric(float("nan"))), "INVALID_VALUE"),
])
def test_malformed_claims_are_rejected(docs, claim, reason):
    assert run(docs, "D01", claim).rejected[0].reason == reason


def test_fact_value_comes_from_profiler_and_is_exact_and_observed(docs):
    result = run(docs, "D02", ExtractedClaim(kind="METRIC", claim="mean minutes", fact_id="D02-S1-C1-MEAN",
                                             metric=metric(6.0, precision="approximate", unit="minutes per item",
                                                           measure="effort_time")))
    assert result.rejected == []
    m = result.metrics[0]
    assert (m.value, m.precision, m.label) == (6.0, "exact", "OBSERVED")
    assert result.evidence[0].reference.fact_id == "D02-S1-C1-MEAN"


def test_fact_metrics_carry_the_profiler_statistic_and_text_metrics_do_not(docs):
    fact = run(docs, "D02", ExtractedClaim(kind="METRIC", claim="mean minutes", fact_id="D02-S1-C1-MEAN",
                                           metric=metric(6.0, measure="effort_time", unit="minutes")))
    text = run(docs, "D01", ExtractedClaim(kind="METRIC", claim="minutes each",
                                           quote="Each one takes about 45 minutes.",
                                           metric=metric(45, measure="effort_time", unit="minutes per item")))
    assert fact.metrics[0].statistic == "mean"
    assert text.metrics[0].statistic is None


def test_valid_fact_id_with_wrong_value_is_rejected(docs):
    result = run(docs, "D02", ExtractedClaim(kind="METRIC", claim="c", fact_id="D02-S1-C1-MEAN", metric=metric(6.5)))
    assert result.rejected[0].reason == "VALUE_MISMATCH"


@pytest.mark.parametrize("doc_id,fact_id,reason", [
    ("D02", "D02-S1-C9-MEAN", "UNKNOWN_FACT"),
    ("D01", "D02-S1-ROWS", "FACT_DOCUMENT_MISMATCH"),
    ("D09", "D02-S1-ROWS", "UNKNOWN_DOCUMENT"),
])
def test_incorrect_fact_references_are_rejected(docs, doc_id, fact_id, reason):
    assert run(docs, doc_id, ExtractedClaim(kind="PAIN", claim="c", fact_id=fact_id)).rejected[0].reason == reason


def test_rejections_do_not_consume_ids(docs):
    result = run(docs, "D01",
                 ExtractedClaim(kind="PAIN", claim="bad", quote="this text is not in the document"),
                 ExtractedClaim(kind="PAIN", claim="good", quote="Each one takes about 45 minutes"))
    assert [e.id for e in result.evidence] == ["E001"]


def test_repeated_quote_records_occurrence_count():
    docs, _ = load_documents([("a.txt", b"The same sentence here.\nThe same sentence here.\n")])
    result = run(docs, "D01", ExtractedClaim(kind="PAIN", claim="c", quote="the same sentence here"))
    assert result.evidence[0].reference.location.occurrences == 2
    assert result.evidence[0].reference.location.line_start == 1


def test_provenance_follows_reference_not_file_format():
    sheet = workbook_bytes({"Notes": [["Note"], ["Volumes doubled last month according to the team lead"]],
                            "Data": [["Minutes"], [3], [5]]})
    docs, _ = load_documents([("log.xlsx", sheet)])
    result = run(docs, "D01",
                 ExtractedClaim(kind="CONTEXT", claim="note", quote="Volumes doubled last month according"),
                 ExtractedClaim(kind="METRIC", claim="mean", fact_id="D01-S2-C1-MEAN",
                                metric=metric(4, measure="effort_time", unit="minutes per item")))
    assert [e.label for e in result.evidence] == ["REPORTED", "OBSERVED"]
