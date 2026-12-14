"""Business-facing wording for a RunResult, used by the Streamlit UI.

Pure functions over the existing contracts: nothing here computes, infers, or
re-derives a business figure. Numbers come from verified `Metric`/`Evidence`
objects or from `Impact` objects computed by `sizing.py`. A value that was not
calculated is described as not calculated, never shown as zero.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from discoverylens.models import (
    Comparison,
    Evidence,
    LoadIssue,
    Metric,
    Opportunity,
    RunResult,
)
from discoverylens.report import CATEGORY_NAMES, source_reference
from discoverylens.text import ROLE_NAMES, describe_input, fmt

SIZING_LABELS = {
    "SIZED": "Impact quantified",
    "CONFLICTING_EVIDENCE": "Conflicting evidence",
    "NEEDS_INFORMATION": "Insufficient information",
}
PROVENANCE_LABELS = {
    "OBSERVED": "Observed (computed from records)",
    "REPORTED": "Reported (stated in a document)",
    "USER_ASSUMPTION": "Your assumption",
    "CALCULATED": "Calculated by DiscoveryLens",
}
RUN_STATUS_TEXT = {
    "COMPLETE": "Analysis complete",
    "PARTIAL": "Analysis incomplete: some documents or steps failed",
    "FAILED": "Analysis failed",
}
EXECUTION_NOTE = ("“Complete” means every analysis step ran. It does not guarantee that the findings are "
                  "correct: review the supporting evidence before relying on them.")
STAGE_LABELS = {
    "read": "Reading documents",
    "security_scan": "Screening documents for embedded instructions",
    "extract": "Extracting relevant evidence",
    "verify": "Verifying source references",
    "consolidate": "Identifying business opportunities",
    "compare_and_size": "Checking conflicting information and sizing current-state effort",
    "recommend": "Drafting recommendations",
    "gate": "Running quality checks and preparing your report",
}
CATEGORY_LABELS = CATEGORY_NAMES
_ROLE_CODE = re.compile("|".join(sorted(ROLE_NAMES, key=len, reverse=True)))


@dataclass(frozen=True)
class Overview:
    documents_submitted: int
    documents_processed: int
    files_not_loaded: int
    opportunities: int
    quantified: int
    conflicting_or_insufficient: int


def overview(result: RunResult) -> Overview:
    statuses = result.diagnostics.document_statuses
    processed = sum(s.status == "OK" for s in statuses) if statuses else 0
    opps = result.opportunities
    return Overview(
        documents_submitted=len(result.documents) + len(result.diagnostics.load_issues),
        documents_processed=processed,
        files_not_loaded=len(result.diagnostics.load_issues),
        opportunities=len(opps),
        quantified=sum(o.sizing.impact is not None for o in opps),
        conflicting_or_insufficient=sum(o.sizing.status != "SIZED" for o in opps),
    )


def humanize(text: str) -> str:
    """Replace internal sizing-role codes with plain-language names."""
    return _ROLE_CODE.sub(lambda m: ROLE_NAMES[m.group(0)], text)


def load_issue_message(issue: LoadIssue) -> str:
    if issue.reason == "UNSUPPORTED_FORMAT":
        return f"{issue.filename}: this file type is not supported. Use .txt, .md or .xlsx files."
    if issue.reason == "EMPTY":
        return f"{issue.filename}: the file is empty, so there is nothing to analyze."
    return f"{issue.filename}: the file could not be read ({issue.detail})."


def describe_metric(m: Metric, filenames: dict[str, str]) -> str:
    context = ", ".join(x for x in (m.unit, m.period_reference, m.scope) if x)
    precision = "exact" if m.precision == "exact" else "approximate"
    return (f"{fmt(m.value)} ({context}; {PROVENANCE_LABELS[m.label].split(' (')[0].lower()}, {precision}, "
            f"{filenames.get(m.document_id, m.document_id)})")


def contradictions(o: Opportunity, filenames: dict[str, str]) -> list[str]:
    """Every contradiction found by code within the opportunity, with both values and their sources."""
    metrics = {m.id: m for m in o.metrics}
    seen: set[tuple[str, str]] = set()
    lines = []
    found: list[Comparison] = [*o.sizing.conflicting_comparisons,
                               *(c for c in o.comparisons if c.outcome == "CONTRADICTION")]
    for c in found:
        key = tuple(sorted((c.metric_a, c.metric_b)))
        if key in seen:
            continue
        seen.add(key)
        a, b = metrics.get(c.metric_a), metrics.get(c.metric_b)
        if a and b:
            lines.append(f"Sources disagree: {describe_metric(a, filenames)} vs {describe_metric(b, filenames)}. "
                         f"{c.explanation}")
        else:
            lines.append(f"Sources disagree ({c.metric_a} vs {c.metric_b}): {c.explanation}")
    return lines


def impact_text(o: Opportunity) -> str:
    """Current-state impact. Only an `Impact` computed by code is shown as a number."""
    impact = o.sizing.impact
    if impact is None:
        if o.sizing.status == "CONFLICTING_EVIDENCE":
            return "Not quantified: the sources disagree on an input needed for the calculation."
        if o.sizing.block == "UNRECONCILED_INPUTS":
            return ("Not quantified: the documents give values for an input that could not be reconciled. "
                    "The notes below list the values to clarify.")
        if o.sizing.block == "INCOMPATIBLE_INPUTS":
            return ("Not quantified: the available inputs do not describe the same items or period, "
                    "so multiplying them would be misleading.")
        return "Not quantified: the documents do not contain all the inputs needed for the calculation."
    text = f"{fmt(impact.hours_per_month)} staff hours per month"
    if impact.cost_per_month is not None:
        text += f" · about ${fmt(impact.cost_per_month)} per month in staff cost"
    else:
        text += " · cost not calculated (no hourly rate available)"
    return text


def impact_inputs(o: Opportunity) -> list[str]:
    impact = o.sizing.impact
    if impact is None:
        return []
    lines = [f"{PROVENANCE_LABELS['CALCULATED']}: {humanize(impact.formula)}"]
    lines += [describe_input(i) for i in impact.inputs]
    if impact.rate_input:
        lines.append(describe_input(impact.rate_input))
    return lines


def support_label(o: Opportunity) -> str:
    if o.corroborated:
        return f"Corroborated by {len(o.document_ids)} documents"
    return "Single source (one document)"


def evidence_items(o: Opportunity, result: RunResult) -> list[tuple[Evidence, str, str]]:
    """(evidence, provenance label, source reference) for each supporting item."""
    evidence = {e.id: e for e in result.evidence}
    filenames = {d.id: d.filename for d in result.documents}
    return [(evidence[eid], PROVENANCE_LABELS[evidence[eid].label], source_reference(evidence[eid], filenames))
            for eid in o.evidence_ids if eid in evidence]


@dataclass(frozen=True)
class UsageSummary:
    """Model usage. `None` means not applicable or not measured, never zero usage."""

    model_calls: int | None
    scripted_responses: int | None
    failed_calls: int | None
    retries: int | None
    input_tokens: int | None
    output_tokens: int | None
    cost: str
    latency_by_stage_s: dict[str, float]
    reasoning_tokens: int | None = None      # None: not reported by the provider
    cached_input_tokens: int | None = None   # None: not reported by the provider

    @property
    def reasoning_tokens_text(self) -> str:
        return "not reported" if self.reasoning_tokens is None else f"{self.reasoning_tokens:,}"

    @property
    def cached_input_tokens_text(self) -> str:
        return "not reported" if self.cached_input_tokens is None else f"{self.cached_input_tokens:,}"


def usage(result: RunResult) -> UsageSummary:
    calls = result.diagnostics.llm_calls
    if result.mode == "demo":
        return UsageSummary(None, len(calls), None, None, None, None,
                            "Not applicable (demo mode: no model was called)", {})
    latency: dict[str, float] = defaultdict(float)
    for c in calls:
        latency[c.stage] += c.latency_ms / 1000
    d = result.diagnostics
    cost = (f"about ${d.estimated_cost_usd:.4f}" if d.estimated_cost_usd is not None
            else f"Unknown ({d.cost_note or 'pricing not configured'})")
    return UsageSummary(len(calls), None, sum(not c.success for c in calls),
                        sum(max(c.attempts - 1, 0) for c in calls),
                        sum(c.input_tokens for c in calls), sum(c.output_tokens for c in calls),
                        cost, dict(latency), _reported_sum(c.reasoning_tokens for c in calls),
                        _reported_sum(c.cached_input_tokens for c in calls))


def _reported_sum(values) -> int | None:
    """Sum of the values the provider reported; None when no call reported one (unknown, not zero)."""
    reported = [v for v in values if v is not None]
    return sum(reported) if reported else None
