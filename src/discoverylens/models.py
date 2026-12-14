"""Data contracts shared by every pipeline stage.

Two families of models live here:

- LLM-facing models (``Extracted*``) describe what a model may *propose*.
  They carry no identifiers, locations, or verification status.
- Verified models (``Evidence``, ``Metric``, ...) are created only by
  deterministic code after verification. Identifiers are assigned by code.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---------------------------------------------------------------- vocabularies

DocumentKind = Literal["text", "spreadsheet"]
EvidenceLabel = Literal["OBSERVED", "REPORTED"]
ClaimKind = Literal["PAIN", "METRIC", "CONTEXT"]
Measure = Literal["count", "headcount", "effort_time", "elapsed_time", "share", "currency_rate", "other"]
Precision = Literal["exact", "approximate"]
# How a spreadsheet fact aggregates its rows. Set by code from profiler metadata, never by the model.
Statistic = Literal["count", "sum", "mean", "min", "max"]
ComparisonOutcome = Literal["CONSISTENT", "CONTRADICTION", "NOT_COMPARABLE"]
SizingStatus = Literal["SIZED", "CONFLICTING_EVIDENCE", "NEEDS_INFORMATION"]
SizingRole = Literal["MONTHLY_VOLUME", "MINUTES_PER_ITEM", "PEOPLE", "HOURS_PER_PERSON_PER_MONTH", "HOURLY_RATE"]
SizingPattern = Literal["VOLUME_X_HANDLING_TIME", "PEOPLE_X_EFFORT"]
# Why sizing stopped short of SIZED when the status is NEEDS_INFORMATION.
SizingBlock = Literal["MISSING_INPUTS", "UNRECONCILED_INPUTS", "INCOMPATIBLE_INPUTS"]
InputLabel = Literal["OBSERVED", "REPORTED", "USER_ASSUMPTION"]
RecommendationCategory = Literal["PROCESS_FIX", "DETERMINISTIC_AUTOMATION", "AI_ASSISTED", "NEEDS_MORE_DISCOVERY"]
FactKind = Literal[
    "row_count", "non_empty_count", "missing_count", "sum", "mean", "min", "max",
    "category_count", "month_count", "mean_rows_per_month", "date_min", "date_max", "value_pattern",
]
RejectionReason = Literal[
    "UNKNOWN_DOCUMENT", "MISSING_REFERENCE", "AMBIGUOUS_REFERENCE", "QUOTE_TOO_SHORT",
    "QUOTE_NOT_FOUND", "UNKNOWN_FACT", "FACT_DOCUMENT_MISMATCH", "NON_NUMERIC_FACT",
    "MISSING_METRIC", "INVALID_VALUE", "VALUE_NOT_IN_QUOTE", "VALUE_MISMATCH",
]


# ---------------------------------------------------------------- documents

class SheetFact(_Frozen):
    """A value computed deterministically from workbook data, with provenance."""

    id: str
    document_id: str
    sheet: str
    column: str | None
    kind: FactKind
    key: str | None = None  # category value, month (YYYY-MM), or pattern
    value: int | float | str
    rows_used: int
    description: str


class SheetProfile(_Frozen):
    name: str
    index: int
    row_count: int
    columns: list[str]
    fully_extracted: bool  # small sheets are rendered in full into the document text


class SourceDocument(_Frozen):
    id: str
    filename: str
    kind: DocumentKind
    text: str  # full text for text files; rendered small sheets + sheet summaries for workbooks
    sheets: list[SheetProfile] = []
    facts: list[SheetFact] = []


class LoadIssue(_Frozen):
    filename: str
    reason: Literal["UNSUPPORTED_FORMAT", "EMPTY", "UNREADABLE"]
    detail: str


# ---------------------------------------------------------------- LLM-facing proposals

class _LLMOutput(BaseModel):
    """Base for model-facing schemas: unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")


class ExtractedMetric(_LLMOutput):
    value: float
    precision: Precision
    measure: Measure
    unit: str
    period_reference: str | None = None
    scope: str | None = None
    process: str | None = None
    population: str | None = None
    denominator: str | None = None
    inferred_dimensions: list[str] = []  # context fields filled by inference rather than stated in the source


class ExtractedClaim(_LLMOutput):
    kind: ClaimKind
    claim: str
    quote: str | None = None    # for text sources
    fact_id: str | None = None  # for spreadsheet facts
    metric: ExtractedMetric | None = None


class ExtractionOutput(_LLMOutput):
    """What the model returns for one document. The document ID is attached by code."""

    claims: list[ExtractedClaim]


class DocumentExtraction(BaseModel):
    document_id: str
    claims: list[ExtractedClaim]


class MetricContext(_LLMOutput):
    """Consolidated comparison context for one verified metric (no value: values come from verification)."""

    metric_id: str
    measure: Measure
    unit: str
    period_reference: str | None
    scope: str | None
    process: str | None
    population: str | None
    denominator: str | None


class ProposedRole(_LLMOutput):
    metric_id: str
    role: SizingRole


class ProposedOpportunity(_LLMOutput):
    title: str
    summary: str
    evidence_ids: list[str]
    metric_contexts: list[MetricContext]
    sizing_roles: list[ProposedRole]
    missing_information: list[str]


class ConsolidationOutput(_LLMOutput):
    opportunities: list[ProposedOpportunity]


class ProposedRecommendation(_LLMOutput):
    opportunity_id: str
    category: RecommendationCategory
    initiative: str
    rationale: str
    evidence_ids: list[str]
    limitations: list[str]
    follow_up_questions: list[str]


class RecommendationOutput(_LLMOutput):
    recommendations: list[ProposedRecommendation]


# ---------------------------------------------------------------- verified evidence

class TextLocation(_Frozen):
    line_start: int
    line_end: int
    char_start: int
    char_end: int
    occurrences: int  # how many times the normalized quote appears in the document


class TextReference(_Frozen):
    kind: Literal["text"] = "text"
    document_id: str
    quote: str  # exact original text at the matched location, not the LLM's version
    location: TextLocation


class FactReference(_Frozen):
    kind: Literal["fact"] = "fact"
    document_id: str
    fact_id: str
    description: str
    value: int | float | str


class Evidence(_Frozen):
    id: str
    document_id: str
    kind: ClaimKind
    claim: str
    label: EvidenceLabel
    reference: Annotated[TextReference | FactReference, Field(discriminator="kind")]
    # Verification proves the citation exists. Whether the claim faithfully
    # represents it is evaluated separately and is not asserted here.
    citation_verified: Literal[True] = True
    semantic_check: Literal["NOT_PERFORMED"] = "NOT_PERFORMED"


class Metric(_Frozen):
    id: str
    evidence_id: str
    document_id: str
    label: EvidenceLabel
    value: float
    precision: Precision
    measure: Measure
    unit: str
    period_reference: str | None = None
    scope: str | None = None
    process: str | None = None
    population: str | None = None
    denominator: str | None = None
    inferred_dimensions: list[str] = []
    statistic: Statistic | None = None  # None for values stated in text
    # "lower"/"upper" when the quoted text states the value as a bound ("20 minutes or more",
    # "at most 3"). Set by code from the quote with a conservative keyword check.
    bound: Literal["lower", "upper"] | None = None


class RejectedClaim(_Frozen):
    document_id: str
    claim: str
    reason: RejectionReason
    detail: str


class VerificationResult(_Frozen):
    evidence: list[Evidence]
    metrics: list[Metric]
    rejected: list[RejectedClaim]


# ---------------------------------------------------------------- comparison and sizing

class Comparison(_Frozen):
    metric_a: str
    metric_b: str
    outcome: ComparisonOutcome
    differing_dimensions: list[str]
    unknown_dimensions: list[str]
    relative_difference: float | None
    tolerance_used: float | None
    explanation: str


class RoleAssignment(_Frozen):
    metric_id: str
    role: SizingRole


class ImpactInput(_Frozen):
    role: SizingRole
    value: float
    label: InputLabel
    metric_id: str | None  # None only for user assumptions
    source_documents: list[str]
    corroborated: bool


class Impact(_Frozen):
    pattern: SizingPattern
    formula: str
    hours_per_month: float
    cost_per_month: float | None
    inputs: list[ImpactInput]
    rate_input: ImpactInput | None
    single_source: bool


class SizingResult(_Frozen):
    """Sizing readiness. SIZED means the current-state effort could be calculated
    from traceable inputs; it does not mean the business case is validated."""

    status: SizingStatus
    impact: Impact | None
    missing_inputs: list[str]
    conflicting_comparisons: list[Comparison]
    notes: list[str]  # includes why each proposed input was accepted, rejected, or selected
    proposed_roles: list[RoleAssignment] = []  # role assignments proposed by the model, before validation
    block: SizingBlock | None = None  # set when status is NEEDS_INFORMATION


# ---------------------------------------------------------------- opportunities and report

class Recommendation(_Frozen):
    """A proposed action (a hypothesis), never an established fact."""

    category: RecommendationCategory
    initiative: str
    rationale: str
    evidence_ids: list[str]
    limitations: list[str]
    source: Literal["MODEL", "GATE_FALLBACK"]


class Opportunity(_Frozen):
    id: str
    title: str
    summary: str
    evidence_ids: list[str]
    document_ids: list[str]
    corroborated: bool  # supported by evidence from more than one document
    metrics: list[Metric]  # verified metrics with the consolidated comparison context
    comparisons: list[Comparison]
    sizing: SizingResult
    missing_information: list[str]
    follow_up_questions: list[str]
    recommendation: Recommendation | None


# ---------------------------------------------------------------- diagnostics

class SecurityFlag(_Frozen):
    document_id: str
    pattern: str
    line: int
    excerpt: str


class StageTiming(_Frozen):
    stage: str
    duration_ms: float


LLMErrorKind = Literal["AUTHENTICATION", "PERMISSION", "BAD_REQUEST", "NOT_FOUND", "RATE_LIMIT", "TIMEOUT",
                       "CONNECTION", "SERVER", "REFUSAL", "TRUNCATED", "MALFORMED", "CONFIGURATION", "OTHER"]


class LLMCallRecord(_Frozen):
    stage: str
    document_id: str | None
    model: str               # requested model
    served_model: str | None  # model that produced the response (may differ after a refusal fallback)
    input_tokens: int
    output_tokens: int               # includes reasoning tokens where the provider reports them
    latency_ms: float
    attempts: int
    success: bool
    stop_reason: str | None = None
    error_kind: LLMErrorKind | None = None
    error: str | None = None
    reasoning_tokens: int | None = None      # subset of output_tokens; None = not reported by the provider
    cached_input_tokens: int | None = None   # subset of input_tokens; None = not reported by the provider


class InvalidReference(_Frozen):
    stage: str
    reference: str
    detail: str


class GateIssue(_Frozen):
    opportunity_id: str | None
    rule: str
    detail: str
    action: str


class DocumentStatus(_Frozen):
    document_id: str
    filename: str
    status: Literal["OK", "FAILED"]
    claims_proposed: int
    claims_verified: int
    claims_rejected: int
    error: str | None = None


class Diagnostics(BaseModel):
    load_issues: list[LoadIssue] = []
    document_statuses: list[DocumentStatus] = []
    rejected_claims: list[RejectedClaim] = []
    quarantined_evidence: list[Evidence] = []
    invalid_references: list[InvalidReference] = []
    security_flags: list[SecurityFlag] = []
    gate_issues: list[GateIssue] = []
    unassigned_metric_ids: list[str] = []
    stage_timings: list[StageTiming] = []
    llm_calls: list[LLMCallRecord] = []
    estimated_cost_usd: float | None = None
    cost_note: str = ""


RunStatus = Literal["COMPLETE", "PARTIAL", "FAILED"]
RunMode = Literal["live", "demo"]  # demo = scripted (mocked) model responses; no model was called


class RunResult(_Frozen):
    run_id: str
    status: RunStatus
    status_reasons: list[str]
    model: str
    started_at: str
    hourly_rate_assumption: float | None
    documents: list[SourceDocument]
    evidence: list[Evidence]
    metrics: list[Metric]
    opportunities: list[Opportunity]
    diagnostics: Diagnostics
    mode: RunMode = "live"
    duration_ms: float | None = None  # wall-clock time of run_pipeline
    provider: str | None = None       # "openai" or "anthropic" for live runs; None for demo/scripted runs
