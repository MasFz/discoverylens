"""Quality gate: enforces invariants that code can check deterministically.

It is NOT a semantic hallucination detector. It cannot tell whether a
recommendation is wise or a summary faithful; it checks references, required
fields, categories, figure traceability, and impact consistency, and replaces
anything that fails with an explicit, conservative fallback.
"""

from __future__ import annotations

import math

from discoverylens.consolidate import OpportunityDraft
from discoverylens.models import (
    Comparison,
    Evidence,
    GateIssue,
    Opportunity,
    ProposedRecommendation,
    Recommendation,
    SizingResult,
)
from discoverylens.text import ROLE_NAMES, fmt, missing_input_question
from discoverylens.verify import _NUMBER_RE

SMALL_INTEGER_MAX = 12  # small counts ("two sources", "three steps") are allowed in model text


def _number_candidates(text: str) -> list[tuple[str, list[tuple[float, float]]]]:
    """Each number token with its candidate values and rounding tolerance.

    A written figure matches a value only if it is that value rounded to the
    precision written: "124.58" matches 124.5833 (tolerance 0.005), "401" does
    not match 400 (tolerance 0.5). Percentages also match their fraction.
    """
    out = []
    for m in _NUMBER_RE.finditer(text):
        value = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        tol = 0.5 * 10 ** -(len(m.group(2)) - 1 if m.group(2) else 0)
        candidates = [(value, tol)] + ([(value / 100, tol / 100)] if m.group(3) else [])
        out.append((m.group(0).strip(), candidates))
    return out


def allowed_numbers(draft: OpportunityDraft, sizing: SizingResult, evidence_by_id: dict[str, Evidence]) -> set[float]:
    allowed: set[float] = set()
    for eid in draft.evidence_ids:
        ref = evidence_by_id[eid].reference
        source = ref.quote if ref.kind == "text" else f"{ref.description} {ref.value}"
        for _, candidates in _number_candidates(source):
            allowed |= {v for v, _ in candidates}
        if ref.kind == "fact" and not isinstance(ref.value, str):
            allowed.add(float(ref.value))
    allowed |= {m.value for m in draft.metrics.values()}
    if sizing.impact:
        allowed |= {sizing.impact.hours_per_month, *(i.value for i in sizing.impact.inputs)}
        if sizing.impact.cost_per_month is not None:
            allowed.add(sizing.impact.cost_per_month)
        if sizing.impact.rate_input:
            allowed.add(sizing.impact.rate_input.value)
    return allowed


def untraceable_numbers(text: str, allowed: set[float]) -> list[str]:
    bad = []
    for token, candidates in _number_candidates(text):
        value = candidates[0][0]
        if "$" not in token and "%" not in token and value.is_integer() and 0 <= value <= SMALL_INTEGER_MAX:
            continue
        if not any(abs(v - a) <= tol + 1e-9 for v, tol in candidates for a in allowed):
            bad.append(token)
    return bad


def deterministic_questions(sizing: SizingResult, metrics_by_id: dict, documents: dict) -> list[str]:
    questions = []
    for c in sizing.conflicting_comparisons:
        a, b = metrics_by_id[c.metric_a], metrics_by_id[c.metric_b]
        questions.append(
            f"Sources disagree: {documents[a.document_id].filename} gives {fmt(a.value)} and "
            f"{documents[b.document_id].filename} gives {fmt(b.value)} ({a.unit}, {a.period_reference}). "
            "Which figure is correct, and how is it counted?")
    if sizing.status == "NEEDS_INFORMATION":
        questions += [missing_input_question(m) for m in sizing.missing_inputs]
    return questions


def _fallback(draft: OpportunityDraft, reason: str) -> Recommendation:
    return Recommendation(
        category="NEEDS_MORE_DISCOVERY",
        initiative="Validate this pain point with additional discovery before selecting an initiative.",
        rationale=f"The quality gate did not accept a model recommendation: {reason}",
        evidence_ids=list(draft.evidence_ids), limitations=[], source="GATE_FALLBACK")


def gate_opportunity(draft: OpportunityDraft, sizing: SizingResult, comparisons: list[Comparison],
                     proposal: ProposedRecommendation | None, evidence_by_id: dict[str, Evidence],
                     documents: dict) -> tuple[Opportunity, list[GateIssue]]:
    issues: list[GateIssue] = []

    def issue(rule: str, detail: str, action: str) -> None:
        issues.append(GateIssue(opportunity_id=draft.id, rule=rule, detail=detail, action=action))

    allowed = allowed_numbers(draft, sizing, evidence_by_id)

    # Impact consistency (defensive: sizing is deterministic, so failures indicate a bug).
    if (sizing.status == "SIZED") != (sizing.impact is not None):
        issue("IMPACT_STATUS", "Sizing status and impact disagree.", "impact removed")
        sizing = sizing.model_copy(update={"status": "NEEDS_INFORMATION", "impact": None})
    elif sizing.impact:
        i = sizing.impact
        expected = (i.inputs[0].value * i.inputs[1].value / 60 if i.pattern == "VOLUME_X_HANDLING_TIME"
                    else i.inputs[0].value * i.inputs[1].value)
        cost_ok = (i.cost_per_month is None) == (i.rate_input is None)
        if not math.isclose(expected, i.hours_per_month, rel_tol=1e-9) or not cost_ok:
            issue("IMPACT_RECOMPUTE", "Impact does not match its inputs.", "impact removed")
            sizing = sizing.model_copy(update={"status": "NEEDS_INFORMATION", "impact": None})

    title, summary = draft.title, draft.summary
    if not title:
        issue("REQUIRED_FIELD", "Missing title.", "placeholder title")
        title = f"Opportunity {draft.id}"
    bad = untraceable_numbers(title, allowed)
    if bad:
        issue("UNTRACEABLE_FIGURE", f"title contains figures not found in verified evidence: {bad}", "title withheld")
        title = f"Opportunity {draft.id}"
    bad = untraceable_numbers(summary, allowed)
    if bad:
        issue("UNTRACEABLE_FIGURE", f"summary contains figures not found in verified evidence: {bad}",
              "summary withheld")
        summary = "Summary withheld by the quality gate (it contained figures not found in verified evidence)."

    recommendation: Recommendation
    if proposal is None:
        issue("MISSING_RECOMMENDATION", "No recommendation was produced.", "fallback recommendation")
        recommendation = _fallback(draft, "no recommendation was produced for this opportunity.")
    else:
        cited = [e for e in proposal.evidence_ids if e in draft.evidence_ids]
        unknown = [e for e in proposal.evidence_ids if e not in draft.evidence_ids]
        if unknown:
            issue("INVALID_REFERENCE", f"Recommendation cited evidence outside the opportunity: {unknown}",
                  "references removed")
        text_fields = [proposal.initiative, proposal.rationale, *proposal.limitations, *proposal.follow_up_questions]
        bad_numbers = sorted({t for f in text_fields for t in untraceable_numbers(f, allowed)})
        if not cited:
            issue("NO_EVIDENCE", "Recommendation cites no verified evidence of this opportunity.", "fallback")
            recommendation = _fallback(draft, "its rationale cited no verified evidence.")
        elif bad_numbers:
            issue("UNTRACEABLE_FIGURE", f"Recommendation contains figures not found in evidence: {bad_numbers}",
                  "fallback")
            recommendation = _fallback(draft, "it contained figures not found in verified evidence.")
        elif not proposal.initiative.strip() or not proposal.rationale.strip():
            issue("REQUIRED_FIELD", "Initiative or rationale is empty.", "fallback")
            recommendation = _fallback(draft, "the initiative or rationale was empty.")
        else:
            recommendation = Recommendation(category=proposal.category, initiative=proposal.initiative.strip(),
                                            rationale=proposal.rationale.strip(), evidence_ids=cited,
                                            limitations=[x.strip() for x in proposal.limitations if x.strip()],
                                            source="MODEL")

    metrics_by_id = draft.metrics
    questions = deterministic_questions(sizing, metrics_by_id, documents)
    if proposal is not None and recommendation.source == "MODEL":
        questions += [q.strip() for q in proposal.follow_up_questions if q.strip() and q.strip() not in questions]

    doc_ids = sorted({evidence_by_id[e].document_id for e in draft.evidence_ids})
    missing = list(draft.missing_information)
    for m in sizing.missing_inputs:
        text = m
        for role, name in ROLE_NAMES.items():
            text = text.replace(role, name)
        if text not in missing:
            missing.append(text)
    opportunity = Opportunity(
        id=draft.id, title=title, summary=summary, evidence_ids=list(draft.evidence_ids), document_ids=doc_ids,
        corroborated=len(doc_ids) > 1, metrics=list(draft.metrics.values()), comparisons=comparisons,
        sizing=sizing, missing_information=missing, follow_up_questions=questions, recommendation=recommendation)
    return opportunity, issues

