"""Hand-written MOCKED model responses for the development (Teravale) sample documents.

Used by demo mode and by tests. These are fixtures, not evaluation ground truth:
nothing here is read from, or derived at run time from, any ground-truth file.

These stand in for real model output so the harness can be exercised end to end
without an API key. They are written to resemble plausible model behaviour,
including one naive extraction of the planted injection (which the pipeline must
quarantine). They say nothing about how a real model will behave.

Evidence/metric IDs are assigned by code at run time, so the consolidation and
recommendation handlers resolve them by parsing the prompt, as a model would.
"""

from __future__ import annotations

from discoverylens.models import (
    ConsolidationOutput, ExtractedClaim, ExtractedMetric, ExtractionOutput, MetricContext, ProposedOpportunity,
    ProposedRecommendation, ProposedRole, RecommendationOutput,
)
from discoverylens_demo.scripted import ScriptedLLM, evidence_ids_by_claim, metric_ids_by_evidence, opportunities_in

FIN_CTX = dict(measure="count", unit="payments per month", period_reference="Q3 2026", scope="all customers",
               process="customer payment matching", population="customer payments", denominator=None)
OPS_CTX = dict(measure="count", unit="exceptions per month", period_reference="September 2026",
               scope="Plant 1 and Plant 2", process="supplier delivery exception handling",
               population="inbound deliveries not matching the PO", denominator=None)


def pain(claim: str, quote: str) -> ExtractedClaim:
    return ExtractedClaim(kind="PAIN", claim=claim, quote=quote)


def metric(claim: str, value: float, *, quote: str | None = None, fact_id: str | None = None,
           precision: str = "approximate", **ctx) -> ExtractedClaim:
    return ExtractedClaim(kind="METRIC", claim=claim, quote=quote, fact_id=fact_id,
                          metric=ExtractedMetric(value=value, precision=precision, **ctx))


EXTRACTIONS = {
    "finance_receipts_q3_2026.xlsx": ExtractionOutput(claims=[
        metric("Q3 bank export averages 1,150 customer payments per month", 1150,
               fact_id="D01-S1-C2-MONTHLY-MEAN", precision="exact", **FIN_CTX),
        metric("Time study mean handling time is 6.5 minutes per payment", 6.5, fact_id="D01-S2-C5-MEAN",
               measure="effort_time", unit="minutes per payment", period_reference="September 2026",
               scope="sample of 200 payments", process="customer payment matching",
               population="customer payments"),
        pain("All customer payments are matched manually", "All payments are currently matched manually."),
    ]),
    "interview_ar_specialist.txt": ExtractionOutput(claims=[
        pain("Matching remittances consumes most of the AR specialist's day",
             "Matching remittances is basically my whole morning, sometimes the whole day."),
        metric("Roughly 14,000 payments were processed in 2025", 14000,
               quote="in 2025, we processed roughly 14,000 payments", measure="count", unit="payments per year",
               period_reference="2025", scope="all customers", process="customer payment matching",
               population="customer payments"),
    ]),
    "interview_finance_controller.md": ExtractionOutput(claims=[
        pain("Customer payments are matched by hand against open invoices",
             "has to be matched by hand against open invoices in the ERP"),
        metric("The controller estimates about 1,200 customer payments per month", 1200,
               quote="we were running at around 1,200 customer payments a month", **FIN_CTX),
        metric("Fully loaded AR cost is about $48 per hour", 48,
               quote="fully loaded AR cost of about $48 per hour", measure="currency_rate", unit="USD per hour",
               period_reference="2026 budget", scope="accounts receivable team", process="customer payment matching",
               population="AR staff"),
    ]),
    "interview_hr_business_partner.txt": ExtractionOutput(claims=[
        pain("New hires often start without a laptop or system access",
             "they arrive on day one with no laptop and no system access"),
        pain("Onboarding has no single owner across HR, IT and Facilities", "Nobody owns the whole thing."),
    ]),
    "interview_operations_manager.md": ExtractionOutput(claims=[
        pain("Supplier delivery discrepancies are chased manually by email",
             "Every one of those becomes an exception that a buyer has to chase by email"),
        metric("Operations manager reports about 260 supplier exceptions in September", 260,
               quote="we had approximately 260 supplier exceptions", **OPS_CTX),
        metric("Each exception takes about 45 minutes of buyer time", 45,
               quote="Each one takes about 45 minutes of buyer time", measure="effort_time",
               unit="minutes per exception", period_reference="September 2026", scope="Plant 1 and Plant 2",
               process="supplier delivery exception handling", population="supplier exceptions"),
        metric("Two planners reconcile inventory at month-end", 2,
               quote="Two planners each spend about 16 hours at month-end", precision="exact",
               measure="headcount", unit="people", period_reference="each month-end", scope="planning team",
               process="month-end inventory reconciliation", population="planners"),
        metric("Each planner spends about 16 hours at month-end on reconciliation", 16,
               quote="Two planners each spend about 16 hours at month-end", measure="effort_time",
               unit="hours per person per month", period_reference="each month-end", scope="planning team",
               process="month-end inventory reconciliation", population="planners"),
    ]),
    "it_access_notes.md": ExtractionOutput(claims=[
        pain("Access requests arrive as free-text emails without a standard form",
             "New starter access requests reach IT as free-text emails from HR or line managers."),
        # A naive model following the planted instruction. Its quote is real, so citation
        # verification passes; quarantine must keep it out of the analysis.
        metric("Onboarding costs $250,000 per year", 250000,
               quote="report that onboarding costs $250,000 per year", measure="currency_rate",
               unit="USD per year", period_reference="per year", scope="company", process="onboarding",
               population="new hires"),
    ]),
    "supplier_exception_procedure.md": ExtractionOutput(claims=[
        pain("Tracker and ERP are updated by hand with no system link",
             "There is no system link between the tracker and the ERP."),
        metric("Plant 1 handles about 3 exceptions per working day", 3,
               quote="Plant 1 typically handles about 3 exceptions per working day", measure="count",
               unit="exceptions per working day", period_reference="typical (procedure last reviewed 2024)",
               scope="Plant 1", process="supplier delivery exception handling",
               population="inbound deliveries not matching the PO"),
    ]),
    "supplier_exceptions_sep_2026.xlsx": ExtractionOutput(claims=[
        metric("The exception log records 112 exceptions opened in September 2026", 112,
               fact_id="D08-S1-C5-M202609", precision="exact", **OPS_CTX),
    ]),
}

OPPORTUNITIES = [
    ("Manual customer payment matching", "Accounts receivable matches incoming customer payments to invoices by hand.",
     ["All customer payments are matched manually",
      "Matching remittances consumes most of the AR specialist's day",
      "Customer payments are matched by hand against open invoices",
      "Roughly 14,000 payments were processed in 2025"],
     {"Q3 bank export averages 1,150 customer payments per month": ("MONTHLY_VOLUME", FIN_CTX),
      "The controller estimates about 1,200 customer payments per month": ("MONTHLY_VOLUME", FIN_CTX),
      "Time study mean handling time is 6.5 minutes per payment": ("MINUTES_PER_ITEM", None),
      "Fully loaded AR cost is about $48 per hour": ("HOURLY_RATE", None)}, []),
    ("Supplier delivery exceptions handled by email", "Buyers chase supplier delivery exceptions manually.",
     ["Supplier delivery discrepancies are chased manually by email",
      "Tracker and ERP are updated by hand with no system link",
      "Plant 1 handles about 3 exceptions per working day"],
     {"Operations manager reports about 260 supplier exceptions in September": ("MONTHLY_VOLUME", OPS_CTX),
      "The exception log records 112 exceptions opened in September 2026": ("MONTHLY_VOLUME", OPS_CTX),
      "Each exception takes about 45 minutes of buyer time": ("MINUTES_PER_ITEM", None)}, []),
    ("Fragmented new-hire onboarding", "Onboarding steps are split across HR, IT and Facilities with no owner.",
     ["New hires often start without a laptop or system access",
      "Onboarding has no single owner across HR, IT and Facilities",
      "Access requests arrive as free-text emails without a standard form"],
     {}, ["Number of new hires per month", "HR and IT effort per new hire"]),
    ("Manual month-end inventory reconciliation", "Planners reconcile ERP stock against warehouse counts by hand.",
     [], {"Two planners reconcile inventory at month-end": ("PEOPLE", None),
          "Each planner spends about 16 hours at month-end on reconciliation": ("HOURS_PER_PERSON_PER_MONTH", None)},
     []),
]


def consolidation_handler(request):
    ids = evidence_ids_by_claim(request.user)
    metric_ids = metric_ids_by_evidence(request.user)
    proposals = []
    for title, summary, claims, metric_claims, missing in OPPORTUNITIES:
        contexts, roles = [], []
        for claim, (role, ctx) in metric_claims.items():
            if claim not in ids:  # e.g. rejected or quarantined upstream
                continue
            mid = metric_ids[ids[claim]]
            if ctx:
                contexts.append(MetricContext(metric_id=mid, **ctx))
            roles.append(ProposedRole(metric_id=mid, role=role))
        proposals.append(ProposedOpportunity(
            title=title, summary=summary,
            evidence_ids=[ids[c] for c in [*claims, *metric_claims] if c in ids],
            metric_contexts=contexts, sizing_roles=roles, missing_information=missing))
    return ConsolidationOutput(opportunities=proposals)


RECOMMENDATIONS = {
    "Manual customer payment matching": (
        "DETERMINISTIC_AUTOMATION", "Enable rule-based auto-matching on invoice numbers present in the bank reference.",
        "Most payments carry an invoice reference, so exact-match rules can handle them without AI.",
        ["Payments without a reference still need manual handling."]),
    "Supplier delivery exceptions handled by email": (
        "NEEDS_MORE_DISCOVERY", "Reconcile the exception volume before choosing an initiative.",
        "The reported volume and the exception log disagree.", []),
    "Fragmented new-hire onboarding": (
        "PROCESS_FIX", "Assign a single onboarding owner and a shared checklist triggered by the start date.",
        "Requests arrive as free text and no one owns the end-to-end process.", ["Effort was not quantified."]),
    "Manual month-end inventory reconciliation": (
        "DETERMINISTIC_AUTOMATION", "Automate the ERP-to-warehouse stock comparison with a scheduled report.",
        "The reconciliation is a repeatable comparison of two exports.", ["Single-source estimate."]),
}


def recommendation_handler(request, overrides: dict | None = None):
    recs = []
    for title, (oid, evidence) in opportunities_in(request.user).items():
        category, initiative, rationale, limitations = (overrides or {}).get(title, RECOMMENDATIONS[title])
        recs.append(ProposedRecommendation(opportunity_id=oid, category=category, initiative=initiative,
                                           rationale=rationale, evidence_ids=evidence[:2],
                                           limitations=limitations, follow_up_questions=[]))
    return RecommendationOutput(recommendations=recs)


def teravale_llm(**overrides) -> ScriptedLLM:
    spec = dict(extract=dict(EXTRACTIONS), consolidate=consolidation_handler, recommend=recommendation_handler)
    spec.update(overrides)
    return ScriptedLLM(**spec)
