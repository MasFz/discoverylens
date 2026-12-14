"""Recommendation proposals (LLM). The quality gate decides what is accepted."""

from __future__ import annotations

from discoverylens.consolidate import OpportunityDraft
from discoverylens.llm import LLMRequest, StructuredLLM
from discoverylens.models import (
    Evidence,
    InvalidReference,
    ProposedRecommendation,
    RecommendationOutput,
    SizingResult,
    SourceDocument,
)
from discoverylens.prompts import RECOMMEND_SYSTEM, _escape, evidence_block
from discoverylens.text import describe_sizing


def recommend_user_prompt(items: list[tuple[OpportunityDraft, SizingResult]],
                          evidence_by_id: dict[str, Evidence], documents: dict[str, SourceDocument]) -> str:
    blocks = ["Propose one recommendation per opportunity.\n"]
    for draft, sizing in items:
        evidence = [evidence_by_id[e] for e in draft.evidence_ids]
        blocks.append(f'<opportunity id="{draft.id}">')
        blocks.append(f"Title: {_escape(draft.title)}")
        blocks.append(f"Summary: {_escape(draft.summary)}")
        blocks.append(f"Sizing status (calculated by code): {sizing.status}. {describe_sizing(sizing, numbers=False)}")
        if draft.missing_information:
            blocks.append("Missing information: " + "; ".join(_escape(x) for x in draft.missing_information))
        blocks.append(evidence_block(evidence, list(draft.metrics.values()), documents))
        blocks.append("</opportunity>\n")
    return "\n".join(blocks)


def recommend(llm: StructuredLLM, items: list[tuple[OpportunityDraft, SizingResult]],
              evidence_by_id: dict[str, Evidence], documents: dict[str, SourceDocument]
              ) -> tuple[dict[str, ProposedRecommendation], list[InvalidReference]]:
    if not items:
        return {}, []
    output = llm.complete(LLMRequest(stage="recommend", system=RECOMMEND_SYSTEM,
                                     user=recommend_user_prompt(items, evidence_by_id, documents),
                                     output_type=RecommendationOutput))
    known = {d.id for d, _ in items}
    accepted: dict[str, ProposedRecommendation] = {}
    invalid: list[InvalidReference] = []
    for rec in output.recommendations:
        if rec.opportunity_id not in known:
            invalid.append(InvalidReference(stage="recommend", reference=rec.opportunity_id,
                                            detail="Recommendation for an unknown opportunity."))
        elif rec.opportunity_id in accepted:
            invalid.append(InvalidReference(stage="recommend", reference=rec.opportunity_id,
                                            detail="Duplicate recommendation ignored."))
        else:
            accepted[rec.opportunity_id] = rec
    return accepted, invalid
