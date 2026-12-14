"""Per-document evidence extraction (LLM). Output is a proposal; `verify` decides what survives."""

from __future__ import annotations

from discoverylens.llm import LLMRequest, StructuredLLM
from discoverylens.models import DocumentExtraction, ExtractionOutput, SourceDocument
from discoverylens.prompts import EXTRACT_SYSTEM, extract_user_prompt


def extract_document(llm: StructuredLLM, doc: SourceDocument) -> DocumentExtraction:
    output = llm.complete(LLMRequest(stage="extract", system=EXTRACT_SYSTEM, user=extract_user_prompt(doc),
                                     output_type=ExtractionOutput, document_id=doc.id))
    # The document ID comes from code, never from the model.
    return DocumentExtraction(document_id=doc.id, claims=output.claims)
