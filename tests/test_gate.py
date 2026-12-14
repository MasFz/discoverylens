from __future__ import annotations

from discoverylens.consolidate import OpportunityDraft
from discoverylens.gate import gate_opportunity, untraceable_numbers
from discoverylens.models import (
    Evidence, Impact, ImpactInput, ProposedRecommendation, SizingResult, SourceDocument, TextLocation, TextReference,
)
from tests.conftest import make_metric

DOCS = {"D01": SourceDocument(id="D01", filename="a.md", kind="text", text="x")}


def evidence(eid: str, quote: str) -> Evidence:
    loc = TextLocation(line_start=1, line_end=1, char_start=0, char_end=len(quote), occurrences=1)
    return Evidence(id=eid, document_id="D01", kind="PAIN", claim=quote, label="REPORTED",
                    reference=TextReference(document_id="D01", quote=quote, location=loc))


EVIDENCE = {"E001": evidence("E001", "We handle about 400 invoices a month by hand.")}
DRAFT = OpportunityDraft(id="O01", title="Manual invoices", summary="Invoices are keyed by hand.",
                         evidence_ids=["E001"], metrics={}, roles=[], missing_information=[])
NEEDS = SizingResult(status="NEEDS_INFORMATION", impact=None, missing_inputs=["MINUTES_PER_ITEM"],
                     conflicting_comparisons=[], notes=[])


def proposal(**update) -> ProposedRecommendation:
    base = dict(opportunity_id="O01", category="DETERMINISTIC_AUTOMATION", initiative="Import invoices automatically.",
                rationale="About 400 invoices are keyed manually.", evidence_ids=["E001"], limitations=[],
                follow_up_questions=["Which ERP is used?"])
    return ProposedRecommendation(**{**base, **update})


def test_valid_recommendation_is_accepted_with_deterministic_questions_first():
    opp, issues = gate_opportunity(DRAFT, NEEDS, [], proposal(), EVIDENCE, DOCS)
    assert issues == [] and opp.recommendation.source == "MODEL"
    assert opp.follow_up_questions[0] == "Can you provide the staff minutes of effort per item?"
    assert "Which ERP is used?" in opp.follow_up_questions
    assert "staff minutes of effort per item" in opp.missing_information


def test_missing_recommendation_gets_fallback():
    opp, issues = gate_opportunity(DRAFT, NEEDS, [], None, EVIDENCE, DOCS)
    assert opp.recommendation.source == "GATE_FALLBACK"
    assert opp.recommendation.category == "NEEDS_MORE_DISCOVERY"
    assert [i.rule for i in issues] == ["MISSING_RECOMMENDATION"]


def test_untraceable_figures_in_summary_and_recommendation_are_blocked():
    draft = OpportunityDraft(**{**DRAFT.__dict__, "summary": "Costs $90,000 a year."})
    opp, issues = gate_opportunity(draft, NEEDS, [], proposal(rationale="Saves 35% of effort."), EVIDENCE, DOCS)
    assert "withheld" in opp.summary
    assert opp.recommendation.source == "GATE_FALLBACK"
    assert sum(i.rule == "UNTRACEABLE_FIGURE" for i in issues) == 2


def test_small_integers_and_evidence_numbers_are_allowed():
    allowed = {400.0}
    assert untraceable_numbers("Three steps for the 400 invoices across 2 teams", allowed) == []
    assert untraceable_numbers("about 401 invoices", allowed) == ["401"]
    assert untraceable_numbers("$5 per item", allowed) == ["$5"]


def test_inconsistent_impact_is_removed():
    m1, m2 = make_metric("M1", 400), make_metric("M2", 6, measure="effort_time", unit="minutes per invoice")
    inputs = [ImpactInput(role="MONTHLY_VOLUME", value=400, label="REPORTED", metric_id="M1",
                          source_documents=["D01"], corroborated=False),
              ImpactInput(role="MINUTES_PER_ITEM", value=6, label="REPORTED", metric_id="M2",
                          source_documents=["D01"], corroborated=False)]
    wrong = Impact(pattern="VOLUME_X_HANDLING_TIME", formula="f", hours_per_month=999, cost_per_month=None,
                   inputs=inputs, rate_input=None, single_source=True)
    sizing = SizingResult(status="SIZED", impact=wrong, missing_inputs=[], conflicting_comparisons=[], notes=[])
    draft = OpportunityDraft(**{**DRAFT.__dict__, "metrics": {"M1": m1, "M2": m2}})
    opp, issues = gate_opportunity(draft, sizing, [], proposal(), EVIDENCE, DOCS)
    assert opp.sizing.impact is None and opp.sizing.status == "NEEDS_INFORMATION"
    assert issues[0].rule == "IMPACT_RECOMPUTE"
