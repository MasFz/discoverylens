"""End-to-end harness: ingest -> profile -> extract -> verify -> consolidate -> compare -> size
-> recommend -> gate. The report is rendered from the resulting RunResult (see report.py).

Partial failures are never hidden: each failure is recorded and lowers the run status.
- FAILED: nothing usable could be produced (no readable documents, every extraction
  failed, or consolidation failed).
- PARTIAL: results exist but are incomplete (some documents failed extraction, or the
  recommendation stage failed and gate fallbacks were used).
- COMPLETE: every stage ran. COMPLETE does not mean the findings are correct.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from discoverylens.compare import DEFAULT_TOLERANCE, compare_all
from discoverylens.consolidate import consolidate
from discoverylens.extract import extract_document
from discoverylens.gate import gate_opportunity
from discoverylens.ingest import load_directory
from discoverylens.llm import (
    SYSTEMIC,
    LLMConfig,
    LLMError,
    StructuredLLM,
    estimate_cost,
)
from discoverylens.logging_utils import log_event, stage
from discoverylens.models import (
    Diagnostics,
    DocumentExtraction,
    DocumentStatus,
    Evidence,
    LoadIssue,
    Metric,
    RunMode,
    RunResult,
    SecurityFlag,
    SourceDocument,
)
from discoverylens.recommend import recommend
from discoverylens.security import scan_document
from discoverylens.sizing import size_opportunity
from discoverylens.verify import verify_extractions


def quarantine(evidence: list[Evidence], flags: list[SecurityFlag]) -> tuple[list[Evidence], list[Evidence]]:
    """Separate evidence whose quoted lines overlap a line flagged as instruction-like.

    Quarantined evidence is kept for review in diagnostics but never reaches
    consolidation, sizing, or recommendations.
    """
    flagged = {(f.document_id, f.line) for f in flags}
    kept, held = [], []
    for e in evidence:
        ref = e.reference
        lines = range(ref.location.line_start, ref.location.line_end + 1) if ref.kind == "text" else ()
        (held if any((e.document_id, n) in flagged for n in lines) else kept).append(e)
    return kept, held


# Optional progress hook: called with (stage, detail) when a stage *starts* (and, for
# extraction, before each document). It reports real progress only; it never implies
# that a stage has finished before the next one starts.
ProgressHook = Callable[[str, str | None], None]


def run_pipeline(documents: list[SourceDocument], llm: StructuredLLM, *, load_issues: list[LoadIssue] | None = None,
                 user_hourly_rate: float | None = None, tolerance: float = DEFAULT_TOLERANCE,
                 pricing: LLMConfig | None = None, mode: RunMode = "live",
                 progress: ProgressHook | None = None) -> RunResult:
    run_id = uuid.uuid4().hex[:12]
    started_at = datetime.now(UTC).isoformat()
    clock = time.perf_counter()
    diag = Diagnostics(load_issues=list(load_issues or []))
    reasons: list[str] = []
    first_call = len(llm.calls)
    log_event("run_started", run_id=run_id, provider=getattr(llm, "provider", None), model=llm.model, mode=mode, documents=len(documents))

    def notify(name: str, detail: str | None = None) -> None:
        if progress is not None:
            progress(name, detail)

    @contextmanager
    def tracked(name: str) -> Iterator[None]:
        notify(name)
        with stage(name, diag, run_id=run_id):
            yield

    def finish(status: str, evidence: list[Evidence], metrics: list[Metric], opportunities: list) -> RunResult:
        diag.llm_calls = list(llm.calls[first_call:])
        config = pricing or getattr(llm, "config", None)
        if isinstance(config, LLMConfig):
            diag.estimated_cost_usd, diag.cost_note = estimate_cost(diag.llm_calls, config)
        else:
            diag.cost_note = "Unknown: model pricing is not configured."
        log_event("run_finished", run_id=run_id, status=status, opportunities=len(opportunities),
                  llm_calls=len(diag.llm_calls), evidence=len(evidence),
                  rejected=len(diag.rejected_claims), quarantined=len(diag.quarantined_evidence),
                  invalid_references=len(diag.invalid_references), security_flags=len(diag.security_flags))
        return RunResult(run_id=run_id, status=status, status_reasons=reasons, model=llm.model,
                         started_at=started_at, hourly_rate_assumption=user_hourly_rate, documents=documents,
                         evidence=evidence, metrics=metrics, opportunities=opportunities, diagnostics=diag,
                         mode=mode, duration_ms=(time.perf_counter() - clock) * 1000,
                         provider=getattr(llm, "provider", None))

    if diag.load_issues:
        reasons.append(f"{len(diag.load_issues)} file(s) could not be loaded.")
    if not documents:
        reasons.append("No readable documents were provided.")
        return finish("FAILED", [], [], [])

    with tracked("security_scan"):
        for doc in documents:
            diag.security_flags += scan_document(doc)

    extractions: list[DocumentExtraction] = []
    failed: dict[str, str] = {}
    with tracked("extract"):
        systemic: LLMError | None = None
        for index, doc in enumerate(documents, start=1):
            if systemic is not None:  # do not repeat a call that cannot succeed
                failed[doc.id] = f"SKIPPED after {systemic.kind} error"
                continue
            notify("extract", f"{index} of {len(documents)}: {doc.filename}")
            try:
                extractions.append(extract_document(llm, doc))
            except LLMError as exc:
                failed[doc.id] = str(exc)
                log_event("document_failed", run_id=run_id, document_id=doc.id, error_kind=exc.kind)
                if exc.kind in SYSTEMIC:
                    systemic = exc
                    reasons.append(f"Stopped calling the model after a {exc.kind} error: {exc}")

    with tracked("verify"):
        verification = verify_extractions(documents, extractions)
    diag.rejected_claims = list(verification.rejected)
    evidence, held = quarantine(list(verification.evidence), diag.security_flags)
    held_ids = {e.id for e in held}
    diag.quarantined_evidence = held
    metrics = [m for m in verification.metrics if m.evidence_id not in held_ids]

    proposed = {x.document_id: len(x.claims) for x in extractions}
    for doc in documents:
        diag.document_statuses.append(DocumentStatus(
            document_id=doc.id, filename=doc.filename, status="FAILED" if doc.id in failed else "OK",
            claims_proposed=proposed.get(doc.id, 0),
            claims_verified=sum(e.document_id == doc.id for e in verification.evidence),
            claims_rejected=sum(r.document_id == doc.id for r in verification.rejected),
            error=failed.get(doc.id)))

    if failed:
        names = ", ".join(d.filename for d in documents if d.id in failed)
        reasons.append(f"Extraction failed for {len(failed)} of {len(documents)} document(s): {names}.")
        if len(failed) == len(documents):
            return finish("FAILED", evidence, metrics, [])
    if held:
        reasons.append(f"{len(held)} evidence item(s) quarantined because they quote instruction-like text.")

    documents_by_id = {d.id: d for d in documents}
    try:
        with tracked("consolidate"):
            consolidation = consolidate(llm, evidence, metrics, documents_by_id)
    except LLMError as exc:
        reasons.append(f"Consolidation failed ({exc.kind}); no opportunities could be produced.")
        return finish("FAILED", evidence, metrics, [])
    diag.invalid_references += consolidation.invalid_references
    diag.unassigned_metric_ids = consolidation.unassigned_metric_ids
    if not evidence:
        reasons.append("No verified evidence was found in the documents.")

    sized = []
    with tracked("compare_and_size"):
        for draft in consolidation.drafts:
            comparisons = compare_all(list(draft.metrics.values()), tolerance)
            sizing = size_opportunity(draft.roles, draft.metrics, comparisons, user_hourly_rate)
            sized.append((draft, comparisons, sizing))

    evidence_by_id = {e.id: e for e in evidence}
    proposals: dict = {}
    status = "PARTIAL" if failed else "COMPLETE"
    try:
        with tracked("recommend"):
            proposals, invalid = recommend(llm, [(d, s) for d, _, s in sized], evidence_by_id, documents_by_id)
        diag.invalid_references += invalid
    except LLMError as exc:
        reasons.append(f"Recommendation stage failed ({exc.kind}); conservative fallbacks were used.")
        status = "PARTIAL"

    opportunities = []
    with tracked("gate"):
        for draft, comparisons, sizing in sized:
            opportunity, issues = gate_opportunity(draft, sizing, comparisons, proposals.get(draft.id),
                                                   evidence_by_id, documents_by_id)
            opportunities.append(opportunity)
            diag.gate_issues += issues
    return finish(status, evidence, metrics, opportunities)


def run_directory(directory: Path, llm: StructuredLLM, **kwargs) -> RunResult:
    documents, issues = load_directory(Path(directory))
    return run_pipeline(documents, llm, load_issues=issues, **kwargs)
