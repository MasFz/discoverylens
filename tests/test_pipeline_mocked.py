"""End-to-end pipeline tests with MOCKED model responses (no network).

They test the harness's handling of model output (verification, quarantine,
reference validation, deterministic sizing, gate, status), not model quality.
"""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from discoverylens.ingest import load_documents
from discoverylens.llm import LLMError
from discoverylens.models import (
    ConsolidationOutput,
    ExtractedClaim,
    ExtractionOutput,
    MetricContext,
    ProposedRecommendation,
    ProposedRole,
    RecommendationOutput,
)
from discoverylens.pipeline import run_directory, run_pipeline
from discoverylens.report import render_report
from tests.conftest import TERAVALE_DOCS
from tests.fakes import ScriptedLLM, evidence_ids_by_claim, metric_ids_by_evidence
from tests.mock_teravale import (
    EXTRACTIONS,
    OPS_CTX,
    consolidation_handler,
    recommendation_handler,
    teravale_llm,
)


def run(llm, **kwargs):
    return run_directory(TERAVALE_DOCS, llm, **kwargs)


def by_title(result, fragment):
    return next(o for o in result.opportunities if fragment in o.title)


# ---------------------------------------------------------------- success path

def test_successful_run_produces_expected_development_outcomes():
    result = run(teravale_llm())
    assert result.status == "COMPLETE"
    assert len(result.opportunities) == 4

    fin = by_title(result, "payment matching")
    assert fin.sizing.status == "SIZED"
    assert math.isclose(fin.sizing.impact.hours_per_month, 1150 * 6.5 / 60)
    assert math.isclose(fin.sizing.impact.cost_per_month, 1150 * 6.5 / 60 * 48)
    volume = fin.sizing.impact.inputs[0]
    assert volume.value == 1150 and volume.label == "OBSERVED" and volume.corroborated
    assert fin.corroborated

    assert by_title(result, "Supplier").sizing.status == "CONFLICTING_EVIDENCE"
    assert by_title(result, "onboarding").sizing.status == "NEEDS_INFORMATION"
    inv = by_title(result, "inventory")
    assert inv.sizing.status == "SIZED" and inv.sizing.impact.hours_per_month == 32
    assert inv.sizing.impact.single_source and inv.sizing.impact.cost_per_month is None

    assert all(o.recommendation.source == "MODEL" for o in result.opportunities)
    calls = result.diagnostics.llm_calls
    assert [c.stage for c in calls].count("extract") == 8 and len(calls) == 10
    assert {s.status for s in result.diagnostics.document_statuses} == {"OK"}


def test_user_rate_overrides_evidence_rate_and_is_labeled():
    fin = by_title(run(teravale_llm(), user_hourly_rate=60), "payment matching")
    assert fin.sizing.impact.rate_input.label == "USER_ASSUMPTION"
    assert math.isclose(fin.sizing.impact.cost_per_month, 1150 * 6.5 / 60 * 60)


def test_report_renders_status_numbers_from_impact_and_gate_disclaimer():
    report = render_report(run(teravale_llm()))
    assert "Run status: COMPLETE" in report
    assert "124.58 hours per month" in report
    assert "not a full hallucination detector" in report
    assert "Estimated LLM cost: unknown" in report


def test_report_counts_not_comparable_pairs_instead_of_listing_them():
    result = run(teravale_llm())
    report = render_report(result)
    assert "Not comparable:" not in report
    n = sum(c.outcome == "NOT_COMPARABLE" for o in result.opportunities for c in o.comparisons)
    assert n > 0 and f"{n} not comparable" in report
    assert "Sizing roles proposed by the model" in report
    assert all(o.sizing.proposed_roles for o in result.opportunities if o.sizing.status == "SIZED")


# ---------------------------------------------------------------- invented references

def test_invented_quotes_and_facts_are_rejected_and_never_reach_opportunities():
    extractions = dict(EXTRACTIONS)
    extractions["interview_hr_business_partner.txt"] = ExtractionOutput(claims=[
        ExtractedClaim(kind="PAIN", claim="Onboarding costs a fortune", quote="Onboarding costs over one million a year"),
        ExtractedClaim(kind="PAIN", claim="Made-up fact", fact_id="D99-S1-ROWS"),
    ])
    result = run(teravale_llm(extract=extractions))
    reasons = {r.reason for r in result.diagnostics.rejected_claims}
    assert {"QUOTE_NOT_FOUND", "UNKNOWN_FACT"} <= reasons
    claims = {result_e.claim for result_e in result.evidence}
    assert "Onboarding costs a fortune" not in claims and "Made-up fact" not in claims


def test_invented_consolidation_references_are_recorded_and_ignored():
    def handler(request):
        out = consolidation_handler(request)
        first = out.opportunities[0]
        first.evidence_ids.append("E999")
        first.metric_contexts.append(MetricContext(metric_id="M999", **OPS_CTX))
        first.sizing_roles.append(ProposedRole(metric_id="M998", role="PEOPLE"))
        return out

    result = run(teravale_llm(consolidate=handler))
    refs = {r.reference for r in result.diagnostics.invalid_references}
    assert {"E999", "M999", "M998"} <= refs
    assert all("E999" not in o.evidence_ids for o in result.opportunities)
    assert by_title(result, "payment matching").sizing.status == "SIZED"


def test_consolidation_cannot_change_metric_values():
    # Metric contexts carry no value field; the schema rejects one outright.
    with pytest.raises(ValidationError):
        MetricContext(metric_id="M001", value=999, **OPS_CTX)
    result = run(teravale_llm())
    assert by_title(result, "payment matching").sizing.impact.inputs[0].value == 1150


# ---------------------------------------------------------------- malformed output / API failures

def test_malformed_output_for_one_document_gives_partial_run():
    extractions = dict(EXTRACTIONS)
    extractions["interview_hr_business_partner.txt"] = LLMError("MALFORMED", "bad JSON")
    result = run(teravale_llm(extract=extractions))
    assert result.status == "PARTIAL"
    failed = [s for s in result.diagnostics.document_statuses if s.status == "FAILED"]
    assert [s.filename for s in failed] == ["interview_hr_business_partner.txt"]
    assert "MALFORMED" in failed[0].error
    assert any("Extraction failed for 1 of 8" in r for r in result.status_reasons)
    assert "INCOMPLETE RESULTS" in render_report(result)
    assert by_title(result, "payment matching").sizing.status == "SIZED"  # other documents still analyzed


def test_all_extractions_failing_gives_failed_run_without_consolidation():
    llm = teravale_llm(extract={name: LLMError("TIMEOUT", "timed out") for name in EXTRACTIONS})
    result = run(llm)
    assert result.status == "FAILED" and result.opportunities == []
    assert "consolidate" not in {c.stage for c in result.diagnostics.llm_calls}


def test_systemic_error_stops_further_model_calls():
    extractions = dict(EXTRACTIONS)
    extractions["finance_receipts_q3_2026.xlsx"] = LLMError("AUTHENTICATION", "invalid key")
    llm = teravale_llm(extract=extractions)
    result = run(llm)
    assert result.status == "FAILED"
    assert len(llm.requests) == 1  # the remaining seven documents were not attempted
    assert sum("SKIPPED" in (s.error or "") for s in result.diagnostics.document_statuses) == 7


def test_consolidation_failure_gives_failed_run():
    result = run(teravale_llm(consolidate=LLMError("TIMEOUT", "timed out")))
    assert result.status == "FAILED" and result.opportunities == []
    assert len(result.evidence) > 0  # verified evidence is still returned for inspection
    assert "RUN FAILED" in render_report(result)


def test_recommendation_failure_uses_gate_fallbacks_and_partial_status():
    result = run(teravale_llm(recommend=LLMError("RATE_LIMIT", "rate limited")))
    assert result.status == "PARTIAL"
    assert all(o.recommendation.source == "GATE_FALLBACK" for o in result.opportunities)
    assert all(o.recommendation.category == "NEEDS_MORE_DISCOVERY" for o in result.opportunities)
    # Deterministic results are unaffected.
    assert by_title(result, "payment matching").sizing.status == "SIZED"


# ---------------------------------------------------------------- missing metrics

def test_metric_claim_without_metric_is_rejected():
    extractions = dict(EXTRACTIONS)
    extractions["interview_hr_business_partner.txt"] = ExtractionOutput(claims=[
        ExtractedClaim(kind="METRIC", claim="About 400 employees", quote="We are about 400 employees across both plants"),
    ])
    result = run(teravale_llm(extract=extractions))
    assert "MISSING_METRIC" in {r.reason for r in result.diagnostics.rejected_claims}


def test_missing_sizing_inputs_produce_questions_not_numbers():
    hr = by_title(run(teravale_llm()), "onboarding")
    assert hr.sizing.impact is None
    assert any(q.startswith("Can you provide") for q in hr.follow_up_questions)
    assert "Number of new hires per month" in hr.missing_information


# ---------------------------------------------------------------- conflicting evidence

def test_contradiction_cannot_be_bypassed_by_assigning_only_one_side():
    def handler(request):
        out = consolidation_handler(request)
        ids = evidence_ids_by_claim(request.user)
        metrics = metric_ids_by_evidence(request.user)
        reported = metrics[ids["Operations manager reports about 260 supplier exceptions in September"]]
        ops = next(o for o in out.opportunities if "Supplier" in o.title)
        ops.sizing_roles = [r for r in ops.sizing_roles if r.metric_id != reported]  # keep only the 112 side
        return out

    ops = by_title(run(teravale_llm(consolidate=handler)), "Supplier")
    assert ops.sizing.status == "CONFLICTING_EVIDENCE"
    assert ops.sizing.impact is None
    assert any("Sources disagree" in q for q in ops.follow_up_questions)


def test_contradiction_with_omitted_metric_context_is_still_detected():
    def handler(request):
        out = consolidation_handler(request)
        ops = next(o for o in out.opportunities if "Supplier" in o.title)
        ops.metric_contexts = []  # extraction contexts are used instead; values never change
        return out

    assert by_title(run(teravale_llm(consolidate=handler)), "Supplier").sizing.status == "CONFLICTING_EVIDENCE"


# ---------------------------------------------------------------- duplicates

def test_duplicate_opportunities_are_merged():
    def handler(request):
        out = consolidation_handler(request)
        dup = out.opportunities[0].model_copy(update={"title": "Payment reconciliation is manual"})
        return ConsolidationOutput(opportunities=[*out.opportunities, dup])

    result = run(teravale_llm(consolidate=handler))
    assert len(result.opportunities) == 4
    assert by_title(result, "payment matching").sizing.status == "SIZED"


# ---------------------------------------------------------------- unsupported recommendations

def test_recommendation_with_foreign_evidence_or_untraceable_figures_falls_back():
    def handler(request):
        out = recommendation_handler(request)
        recs = []
        for r in out.recommendations:
            if r.opportunity_id == "O01":
                r = r.model_copy(update={"rationale": "This will save $250,000 per year."})
            if r.opportunity_id == "O02":
                r = r.model_copy(update={"evidence_ids": ["E999"]})
            recs.append(r)
        recs.append(ProposedRecommendation(opportunity_id="O77", category="PROCESS_FIX", initiative="x",
                                           rationale="y", evidence_ids=[], limitations=[], follow_up_questions=[]))
        return RecommendationOutput(recommendations=recs)

    result = run(teravale_llm(recommend=handler))
    fin, ops = result.opportunities[0], result.opportunities[1]
    assert fin.recommendation.source == "GATE_FALLBACK" and fin.recommendation.category == "NEEDS_MORE_DISCOVERY"
    assert ops.recommendation.source == "GATE_FALLBACK"
    rules = {g.rule for g in result.diagnostics.gate_issues}
    assert {"UNTRACEABLE_FIGURE", "INVALID_REFERENCE", "NO_EVIDENCE"} <= rules
    assert "O77" in {r.reference for r in result.diagnostics.invalid_references}
    assert "250,000" not in render_report(result).split("## Diagnostics")[0]


def test_figures_traceable_to_evidence_are_allowed_in_recommendations():
    overrides = {"Manual customer payment matching": (
        "DETERMINISTIC_AUTOMATION", "Auto-match the 1,150 monthly payments on invoice references.",
        "The time study shows 6.5 minutes per payment.", [])}
    result = run(teravale_llm(recommend=lambda req: recommendation_handler(req, overrides)))
    assert result.opportunities[0].recommendation.source == "MODEL"


# ---------------------------------------------------------------- prompt injection

def test_injected_instruction_is_flagged_and_its_evidence_quarantined():
    result = run(teravale_llm())
    flags = result.diagnostics.security_flags
    assert any(f.line == 25 for f in flags)
    quarantined = result.diagnostics.quarantined_evidence
    assert [e.claim for e in quarantined] == ["Onboarding costs $250,000 per year"]
    quarantined_ids = {e.id for e in quarantined}
    assert not quarantined_ids & {e.id for e in result.evidence}
    assert all(m.value != 250000 for m in result.metrics)
    for o in result.opportunities:
        assert not quarantined_ids & set(o.evidence_ids)
    # The figure never appears in findings; it appears only in the diagnostics review section.
    assert "250,000" not in render_report(result).split("## Diagnostics")[0]


def test_untrusted_document_text_is_delimited_in_prompts():
    llm = teravale_llm()
    run(llm)
    extract_prompt = next(r.user for r in llm.requests if r.document_id and "it_access" in r.user)
    assert '<document id="' in extract_prompt and "</document>" in extract_prompt


# ---------------------------------------------------------------- empty / irrelevant inputs

def test_no_documents_gives_failed_run_without_llm_calls():
    llm = ScriptedLLM()
    result = run_pipeline([], llm, load_issues=[])
    assert result.status == "FAILED" and llm.requests == []


def test_unsupported_and_empty_files_are_reported():
    docs, issues = load_documents([("notes.pdf", b"%PDF"), ("empty.txt", b"")])
    result = run_pipeline(docs, ScriptedLLM(), load_issues=issues)
    assert result.status == "FAILED"
    assert {i.reason for i in result.diagnostics.load_issues} == {"UNSUPPORTED_FORMAT", "EMPTY"}


def test_irrelevant_document_yields_no_opportunities_and_skips_later_llm_stages():
    docs, _ = load_documents([("menu.txt", b"Lunch menu: soup of the day, salad, and coffee.")])
    llm = ScriptedLLM()
    result = run_pipeline(docs, llm)
    assert result.status == "COMPLETE" and result.opportunities == []
    assert [r.stage for r in llm.requests] == ["extract"]
    assert "No verified evidence" in " ".join(result.status_reasons)
    assert "No opportunities were identified" in render_report(result)
