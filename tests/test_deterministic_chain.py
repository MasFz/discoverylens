"""verify -> compare -> size on the real development documents, with mocked LLM extractions.

The mocked extractions stand in for the future LLM stage. They are written the
way a model would cite sources: quotes for text, fact IDs for spreadsheets.
"""

import pytest

from discoverylens.compare import compare_all
from discoverylens.ingest import load_directory
from discoverylens.models import DocumentExtraction, ExtractedClaim, ExtractedMetric, RoleAssignment
from discoverylens.sizing import size_opportunity
from discoverylens.verify import verify_extractions
from tests.conftest import TERAVALE_DOCS


@pytest.fixture(scope="module")
def docs():
    documents, issues = load_directory(TERAVALE_DOCS)
    assert issues == []
    return {d.filename: d for d in documents}


def fact_id(doc, sheet, column, kind):
    return next(f.id for f in doc.facts if f.sheet == sheet and f.column == column and f.kind == kind)


def m(value, measure, unit, precision="approximate", period="Q3 2026", scope="all customers",
      process="customer payment reconciliation", population="customer payments"):
    return ExtractedMetric(value=value, precision=precision, measure=measure, unit=unit, period_reference=period,
                           scope=scope, process=process, population=population)


def test_finance_chain_sizes_from_observed_inputs_with_reported_rate(docs):
    receipts = docs["finance_receipts_q3_2026.xlsx"]
    controller = docs["interview_finance_controller.md"]
    specialist = docs["interview_ar_specialist.txt"]
    extractions = [
        DocumentExtraction(document_id=receipts.id, claims=[
            ExtractedClaim(kind="METRIC", claim="Mean payments per month in Q3 2026",
                           fact_id=fact_id(receipts, "Bank Receipts", "Value Date", "mean_rows_per_month"),
                           metric=m(1150, "count", "payments per month")),
            ExtractedClaim(kind="METRIC", claim="Mean handling minutes per payment",
                           fact_id=fact_id(receipts, "Time Study", "Handling Minutes", "mean"),
                           metric=m(6.5, "effort_time", "minutes per payment")),
        ]),
        DocumentExtraction(document_id=controller.id, claims=[
            ExtractedClaim(kind="METRIC", claim="About 1,200 payments a month in Q3",
                           quote="In Q3 we were running at around 1,200 customer payments a month.",
                           metric=m(1200, "count", "payments per month")),
            ExtractedClaim(kind="METRIC", claim="Loaded AR cost $48/hour",
                           quote="fully loaded AR cost of about $48 per hour",
                           metric=m(48, "currency_rate", "USD per hour")),
        ]),
        DocumentExtraction(document_id=specialist.id, claims=[
            ExtractedClaim(kind="METRIC", claim="About 14,000 payments in 2025",
                           quote="Last year, in 2025, we processed roughly 14,000 payments.",
                           metric=m(14000, "count", "payments per year", period="2025")),
            ExtractedClaim(kind="METRIC", claim="Invented figure",  # hallucinated quote must be dropped
                           quote="we process 2,000 payments every month",
                           metric=m(2000, "count", "payments per month")),
        ]),
    ]
    result = verify_extractions(docs.values(), extractions)
    assert [r.reason for r in result.rejected] == ["QUOTE_NOT_FOUND"]
    metrics = {x.id: x for x in result.metrics}
    comparisons = compare_all(result.metrics)
    by_value = {x.value: x.id for x in result.metrics}

    outcome = {frozenset((metrics[c.metric_a].value, metrics[c.metric_b].value)): c.outcome for c in comparisons}
    assert outcome[frozenset((1150, 1200))] == "CONSISTENT"
    assert outcome[frozenset((1150, 14000))] == "NOT_COMPARABLE"
    assert "CONTRADICTION" not in outcome.values()

    roles = [RoleAssignment(metric_id=by_value[1150], role="MONTHLY_VOLUME"),
             RoleAssignment(metric_id=by_value[1200], role="MONTHLY_VOLUME"),
             RoleAssignment(metric_id=by_value[14000], role="MONTHLY_VOLUME"),  # rejected: yearly unit
             RoleAssignment(metric_id=by_value[6.5], role="MINUTES_PER_ITEM"),
             RoleAssignment(metric_id=by_value[48], role="HOURLY_RATE")]
    sizing = size_opportunity(roles, metrics, comparisons)
    assert sizing.status == "SIZED"
    assert sizing.impact.hours_per_month == pytest.approx(124.5833, abs=1e-4)
    assert sizing.impact.cost_per_month == pytest.approx(5980.0, abs=0.01)
    assert sizing.impact.inputs[0].label == "OBSERVED" and sizing.impact.inputs[0].corroborated
    assert sizing.impact.rate_input.label == "REPORTED"
    assert any("payments per year" in n for n in sizing.notes)


def test_operations_chain_detects_contradiction_and_blocks_sizing(docs):
    log = docs["supplier_exceptions_sep_2026.xlsx"]
    manager = docs["interview_operations_manager.md"]
    ctx = dict(period="September 2026", scope="Plant 1 and Plant 2", process="supplier exception handling",
               population="inbound deliveries not matching PO")
    extractions = [
        DocumentExtraction(document_id=log.id, claims=[
            ExtractedClaim(kind="METRIC", claim="112 exceptions logged in September 2026",
                           fact_id=fact_id(log, "Exceptions", None, "row_count"),
                           metric=m(112, "count", "exceptions per month", **ctx)),
            ExtractedClaim(kind="METRIC", claim="Mean resolution 3.25 calendar days",
                           fact_id=fact_id(log, "Exceptions", "Resolution Days", "mean"),
                           metric=m(3.25, "elapsed_time", "calendar days per exception", **ctx)),
        ]),
        DocumentExtraction(document_id=manager.id, claims=[
            ExtractedClaim(kind="METRIC", claim="About 260 exceptions in September 2026",
                           quote="In September 2026, across both plants, we had approximately 260 supplier exceptions.",
                           metric=m(260, "count", "exceptions per month", **ctx)),
            ExtractedClaim(kind="METRIC", claim="45 minutes of buyer time each",
                           quote="Each one takes about 45 minutes of buyer time to sort out",
                           metric=m(45, "effort_time", "buyer minutes per exception",
                                    **{**ctx, "period": None})),
        ]),
    ]
    result = verify_extractions(docs.values(), extractions)
    assert result.rejected == []
    metrics = {x.id: x for x in result.metrics}
    by_value = {x.value: x.id for x in result.metrics}
    comparisons = compare_all(result.metrics)
    contradictions = [c for c in comparisons if c.outcome == "CONTRADICTION"]
    assert len(contradictions) == 1
    assert {metrics[contradictions[0].metric_a].value, metrics[contradictions[0].metric_b].value} == {112, 260}

    roles = [RoleAssignment(metric_id=by_value[112], role="MONTHLY_VOLUME"),
             RoleAssignment(metric_id=by_value[45], role="MINUTES_PER_ITEM")]
    sizing = size_opportunity(roles, metrics, comparisons)
    assert sizing.status == "CONFLICTING_EVIDENCE" and sizing.impact is None
