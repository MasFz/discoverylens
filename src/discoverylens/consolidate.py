"""Opportunity consolidation (LLM proposal + deterministic validation).

The model groups verified evidence, restates comparison context for verified
metrics, and proposes sizing roles. Code then:
- drops references to unknown evidence/metrics (recorded as invalid references);
- never accepts new values: metric values always come from the verified registry;
- adds the evidence of every included metric to the opportunity;
- merges proposals that overlap heavily (duplicate opportunities);
- drops opportunities left without any verified evidence;
- reports metrics that no opportunity uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from discoverylens.llm import LLMRequest, StructuredLLM
from discoverylens.models import (
    ConsolidationOutput,
    Evidence,
    InvalidReference,
    Metric,
    RoleAssignment,
    SourceDocument,
)
from discoverylens.prompts import CONSOLIDATE_SYSTEM, evidence_block

DUPLICATE_OVERLAP = 0.5  # Jaccard overlap of evidence sets above which proposals are merged


@dataclass
class OpportunityDraft:
    id: str
    title: str
    summary: str
    evidence_ids: list[str]
    metrics: dict[str, Metric]           # metric_id -> metric with consolidated context
    roles: list[RoleAssignment]
    missing_information: list[str]
    merged_from: list[str] = field(default_factory=list)


@dataclass
class ConsolidationResult:
    drafts: list[OpportunityDraft]
    invalid_references: list[InvalidReference]
    unassigned_metric_ids: list[str]


def consolidate_user_prompt(evidence: list[Evidence], metrics: list[Metric],
                            documents: dict[str, SourceDocument]) -> str:
    return ("Consolidate the following verified evidence into opportunities.\n\n"
            + evidence_block(evidence, metrics, documents))


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _merge(target: OpportunityDraft, other: OpportunityDraft) -> None:
    target.evidence_ids += [e for e in other.evidence_ids if e not in target.evidence_ids]
    for mid, m in other.metrics.items():
        target.metrics.setdefault(mid, m)
    for r in other.roles:
        if r not in target.roles:
            target.roles.append(r)
    target.missing_information += [x for x in other.missing_information if x not in target.missing_information]
    target.merged_from.append(other.title)


def validate_consolidation(output: ConsolidationOutput, evidence: list[Evidence],
                           metrics: list[Metric]) -> ConsolidationResult:
    evidence_ids = {e.id for e in evidence}
    metric_by_id = {m.id: m for m in metrics}
    invalid: list[InvalidReference] = []
    drafts: list[OpportunityDraft] = []

    def bad(ref: str, detail: str) -> None:
        invalid.append(InvalidReference(stage="consolidate", reference=ref, detail=detail))

    for proposal in output.opportunities:
        ev_ids: list[str] = []
        for eid in proposal.evidence_ids:
            if eid not in evidence_ids:
                bad(eid, f"Unknown evidence ID in '{proposal.title}'.")
            elif eid not in ev_ids:
                ev_ids.append(eid)
        included: dict[str, Metric] = {}
        for ctx in proposal.metric_contexts:
            base = metric_by_id.get(ctx.metric_id)
            if base is None:
                bad(ctx.metric_id, f"Unknown metric ID in '{proposal.title}'.")
                continue
            # Only context fields are taken from the proposal; the value is never touched.
            included[base.id] = base.model_copy(update=ctx.model_dump(exclude={"metric_id"}))
            if base.evidence_id not in ev_ids:
                ev_ids.append(base.evidence_id)
        for m in metrics:  # metrics attached to included evidence are part of the opportunity
            if m.evidence_id in ev_ids and m.id not in included:
                included[m.id] = m
        roles: list[RoleAssignment] = []
        for r in proposal.sizing_roles:
            if r.metric_id not in included:
                bad(r.metric_id, f"Sizing role {r.role} references a metric outside '{proposal.title}'.")
                continue
            assignment = RoleAssignment(metric_id=r.metric_id, role=r.role)
            if assignment not in roles:
                roles.append(assignment)
        if not ev_ids:
            bad(proposal.title, "Opportunity dropped: no verified evidence.")
            continue
        draft = OpportunityDraft(id="", title=proposal.title.strip(), summary=proposal.summary.strip(),
                                 evidence_ids=ev_ids, metrics=included, roles=roles,
                                 missing_information=[x.strip() for x in proposal.missing_information if x.strip()])
        duplicate = next((d for d in drafts if _overlap(set(d.evidence_ids), set(ev_ids)) >= DUPLICATE_OVERLAP
                          or d.title.casefold() == draft.title.casefold()), None)
        if duplicate:
            _merge(duplicate, draft)
        else:
            drafts.append(draft)

    for i, d in enumerate(drafts, start=1):
        d.id = f"O{i:02d}"
    used = {mid for d in drafts for mid in d.metrics}
    return ConsolidationResult(drafts=drafts, invalid_references=invalid,
                               unassigned_metric_ids=[m.id for m in metrics if m.id not in used])


def consolidate(llm: StructuredLLM, evidence: list[Evidence], metrics: list[Metric],
                documents: dict[str, SourceDocument]) -> ConsolidationResult:
    if not evidence:
        return ConsolidationResult(drafts=[], invalid_references=[], unassigned_metric_ids=[])
    output = llm.complete(LLMRequest(stage="consolidate", system=CONSOLIDATE_SYSTEM,
                                     user=consolidate_user_prompt(evidence, metrics, documents),
                                     output_type=ConsolidationOutput))
    return validate_consolidation(output, evidence, metrics)
