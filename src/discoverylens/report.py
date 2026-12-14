"""Markdown report rendered from a RunResult.

Every number in the report comes from verified evidence or from `Impact`
objects computed by code; model-written text is shown only in clearly marked
recommendation sections that passed the quality gate.
"""

from __future__ import annotations

from collections import defaultdict

from discoverylens.models import Evidence, Opportunity, RunResult
from discoverylens.text import describe_input, describe_sizing, fmt

CATEGORY_NAMES = {
    "PROCESS_FIX": "Process fix",
    "DETERMINISTIC_AUTOMATION": "Deterministic automation (no AI needed)",
    "AI_ASSISTED": "AI-assisted",
    "NEEDS_MORE_DISCOVERY": "Needs more discovery",
}
DEMO_BANNER = ("Demo mode — uses synthetic documents and mocked model responses. "
               "No live AI analysis has been performed.")
STATUS_BANNER = {
    "COMPLETE": "All stages ran. Findings still require human review before use.",
    "PARTIAL": "INCOMPLETE RESULTS. Some stages or documents failed; findings below do not cover all inputs.",
    "FAILED": "RUN FAILED. No reliable opportunity report could be produced.",
}


def source_reference(e: Evidence, filenames: dict[str, str]) -> str:
    ref = e.reference
    if ref.kind == "text":
        lines = (f"line {ref.location.line_start}" if ref.location.line_start == ref.location.line_end
                 else f"lines {ref.location.line_start}-{ref.location.line_end}")
        return f'{filenames[e.document_id]}, {lines}: "{ref.quote}"'
    return f"{filenames[e.document_id]}, computed fact {ref.fact_id}: {ref.description} = {ref.value}"


def _opportunity(o: Opportunity, evidence: dict[str, Evidence], filenames: dict[str, str]) -> list[str]:
    out = [f"## {o.id}. {o.title}", "", o.summary, ""]
    support = "corroborated by multiple documents" if o.corroborated else "single document"
    out += [f"**Sizing status:** {o.sizing.status} · **Support:** {support} "
            f"({', '.join(filenames[d] for d in o.document_ids)})", ""]

    out += ["### Evidence (verified citations)", ""]
    for eid in o.evidence_ids:
        e = evidence[eid]
        out.append(f"- **{eid}** [{e.label}, {e.kind}] {e.claim}  \n  Source: {source_reference(e, filenames)}")
    out += ["", "_Citations were checked to exist in the source. Whether each claim faithfully represents "
            "its source was not automatically verified._", ""]

    out += ["### Current-state effort (calculated by code)", "", describe_sizing(o.sizing) + "", ""]
    if o.sizing.impact:
        for i in o.sizing.impact.inputs:
            out.append(f"- {describe_input(i)}")
        if o.sizing.impact.rate_input:
            out.append(f"- {describe_input(o.sizing.impact.rate_input)}")
        out.append("")
    for c in o.sizing.conflicting_comparisons:
        out.append(f"- Contradiction: {c.metric_a} vs {c.metric_b}: {c.explanation}")
    for c in o.comparisons:
        if c.outcome == "CONSISTENT":
            out.append(f"- Consistent: {c.metric_a} vs {c.metric_b}: {c.explanation}")
    # Not-comparable pairs are mostly metrics of different things; listing them buries the findings.
    # They stay in the structured result (run_result.json) and are counted in the diagnostics.
    for n in o.sizing.notes:
        out.append(f"- Note: {n}")
    if o.sizing.conflicting_comparisons or o.sizing.notes or any(c.outcome == "CONSISTENT" for c in o.comparisons):
        out.append("")

    if o.missing_information:
        out += ["### Missing information", ""] + [f"- {m}" for m in o.missing_information] + [""]
    if o.follow_up_questions:
        out += ["### Follow-up questions", ""] + [f"- {q}" for q in o.follow_up_questions] + [""]

    r = o.recommendation
    if r:
        origin = "proposed by the model, accepted by the quality gate" if r.source == "MODEL" \
            else "conservative fallback inserted by the quality gate"
        out += [f"### Recommendation (hypothesis; {origin})", "",
                f"**Category:** {CATEGORY_NAMES[r.category]}", "", f"**Initiative:** {r.initiative}", "",
                f"**Rationale:** {r.rationale}", "", f"**Cites:** {', '.join(r.evidence_ids)}", ""]
        if r.limitations:
            out += ["**Limitations:**", ""] + [f"- {x}" for x in r.limitations] + [""]
    return out


def _reported(values) -> str:
    reported = [v for v in values if v is not None]
    return f"{sum(reported):,}" if reported else "not reported"


def llm_usage_lines(result: RunResult) -> list[str]:
    """Model usage figures. In demo mode none apply: say so rather than showing zeros."""
    d, calls = result.diagnostics, result.diagnostics.llm_calls
    if result.mode == "demo":
        return [f"- Model calls: none. {len(calls)} scripted (mocked) responses were used, so token, "
                "model latency and cost figures are not applicable."]
    out = [f"- LLM calls: {len(calls)} ({sum(not c.success for c in calls)} failed), "
           f"retries: {sum(max(c.attempts - 1, 0) for c in calls)}",
           f"- Tokens: {sum(c.input_tokens for c in calls):,} input, {sum(c.output_tokens for c in calls):,} output"
           f" (reasoning, included in output: {_reported(c.reasoning_tokens for c in calls)}; "
           f"cached input: {_reported(c.cached_input_tokens for c in calls)})"]
    served = sorted({c.served_model for c in calls if c.served_model and c.served_model != c.model})
    snapshots = [m for m in served if m.startswith(f"{result.model}-")]  # dated version of the requested model
    others = [m for m in served if m not in snapshots]
    if snapshots:
        out.append(f"- Model version reported by the provider: {', '.join(snapshots)}")
    if others:
        out.append(f"- Some responses were served by a different model (e.g. a refusal fallback): {', '.join(others)}")
    cost = "unknown" if d.estimated_cost_usd is None else f"about ${d.estimated_cost_usd:.4f}"
    out.append(f"- Estimated LLM cost: {cost} ({d.cost_note})")
    latency: dict[str, float] = defaultdict(float)
    for c in calls:
        latency[c.stage] += c.latency_ms
    if latency:
        out.append("- LLM latency by stage: " + ", ".join(f"{k} {v / 1000:.1f}s" for k, v in latency.items()))
    return out


def _diagnostics(result: RunResult) -> list[str]:
    d = result.diagnostics
    out = ["## Diagnostics", "", f"- Provider: {result.provider or 'not applicable'}", f"- Model: {result.model}",
           f"- Execution mode: {result.mode}"]
    if result.duration_ms is not None:
        out.append(f"- Total runtime: {result.duration_ms / 1000:.2f}s")
    out += llm_usage_lines(result)
    if d.stage_timings:
        out.append("- Stage durations: " + ", ".join(f"{t.stage} {t.duration_ms / 1000:.2f}s" for t in d.stage_timings))
    out.append(f"- Evidence: {len(result.evidence)} verified, {len(d.rejected_claims)} rejected, "
               f"{len(d.quarantined_evidence)} quarantined; {len(result.metrics)} metrics")
    outcomes = [c.outcome for o in result.opportunities for c in o.comparisons]
    out.append(f"- Metric comparisons within opportunities: {outcomes.count('CONSISTENT')} consistent, "
               f"{outcomes.count('CONTRADICTION')} contradictions, {outcomes.count('NOT_COMPARABLE')} not "
               "comparable (each pair and its reason is in the structured result)")
    roles = [f"{o.id}: " + ", ".join(f"{r.metric_id} as {r.role}" for r in o.sizing.proposed_roles)
             for o in result.opportunities if o.sizing.proposed_roles]
    if roles:
        out.append("- Sizing roles proposed by the model (validated by code; see each opportunity's notes): "
                   + "; ".join(roles))
    out.append(f"- Invalid model references: {len(d.invalid_references)}; quality-gate interventions: "
               f"{len(d.gate_issues)}; security flags: {len(d.security_flags)}")
    out.append("")
    if d.document_statuses:
        out += ["| Document | Status | Proposed | Verified | Rejected |", "|---|---|---|---|---|"]
        out += [f"| {s.filename} | {s.status}{' (' + s.error + ')' if s.error else ''} | {s.claims_proposed} | "
                f"{s.claims_verified} | {s.claims_rejected} |" for s in d.document_statuses]
        out.append("")
    if d.load_issues:
        out += ["**Files not loaded:**", ""] + [f"- {i.filename}: {i.reason} ({i.detail})" for i in d.load_issues] + [""]
    if d.security_flags:
        out += ["**Instruction-like text found in documents** (shown for review; such text is never followed):", ""]
        filenames = {doc.id: doc.filename for doc in result.documents}
        out += [f"- {filenames.get(f.document_id, f.document_id)}, line {f.line} ({f.pattern}): {f.excerpt}"
                for f in d.security_flags] + [""]
    if d.quarantined_evidence:
        out += ["**Quarantined evidence** (excluded from analysis):", ""]
        out += [f"- {e.id}: {e.claim}" for e in d.quarantined_evidence] + [""]
    if d.gate_issues:
        out += ["**Quality-gate interventions:**", ""]
        out += [f"- {g.opportunity_id or '-'} {g.rule}: {g.detail} -> {g.action}" for g in d.gate_issues] + [""]
    if d.invalid_references:
        out += ["**Invalid model references (ignored):**", ""]
        out += [f"- {r.stage}: {r.reference}: {r.detail}" for r in d.invalid_references] + [""]
    if d.rejected_claims:
        out += ["**Rejected claims (failed citation verification):**", ""]
        out += [f"- {r.document_id} {r.reason}: {r.claim[:120]}" for r in d.rejected_claims] + [""]
    if d.unassigned_metric_ids:
        out += [f"Verified metrics not used by any opportunity: {', '.join(d.unassigned_metric_ids)}", ""]
    out += ["_The quality gate checks references, required fields, categories, figure traceability and "
            "impact arithmetic. It is not a full hallucination detector: it cannot judge whether a "
            "recommendation is sound or a summary is faithful._", ""]
    return out


def render_report(result: RunResult) -> str:
    filenames = {d.id: d.filename for d in result.documents}
    evidence = {e.id: e for e in result.evidence}
    out = ["# DiscoveryLens opportunity report", ""]
    if result.mode == "demo":
        out += [f"> **{DEMO_BANNER}**", ""]
    out += [f"**Run status: {result.status}.** {STATUS_BANNER[result.status]}", ""]
    out += [f"- {r}" for r in result.status_reasons]
    if result.status_reasons:
        out.append("")
    header = f"Run `{result.run_id}` · {result.mode} mode · started {result.started_at} · {len(result.documents)} document(s)"
    if result.hourly_rate_assumption is not None:
        header += f" · user-supplied hourly rate: {fmt(result.hourly_rate_assumption)}"
    out += [header, "","Facts (verified citations) and calculations (done by code) are shown separately from "
            "recommendations, which are hypotheses for a consultant to review. No savings or ROI are estimated.", ""]
    if not result.opportunities:
        out += ["No opportunities were identified." if result.status != "FAILED" else
                "No opportunities are shown because the run failed.", ""]
    else:
        out += ["| ID | Opportunity | Sizing | Recommendation |", "|---|---|---|---|"]
        for o in result.opportunities:
            hours = f" ({fmt(o.sizing.impact.hours_per_month)} h/month)" if o.sizing.impact else ""
            rec = CATEGORY_NAMES[o.recommendation.category] if o.recommendation else "-"
            out.append(f"| {o.id} | {o.title} | {o.sizing.status}{hours} | {rec} |")
        out.append("")
        for o in result.opportunities:
            out += _opportunity(o, evidence, filenames)
    out += _diagnostics(result)
    return "\n".join(out)
