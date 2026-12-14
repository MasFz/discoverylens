"""Scripted stand-in for the LLM interface, used by demo mode and tests. It never calls a model."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import BaseModel

from discoverylens.llm import LLMError, LLMRequest
from discoverylens.models import LLMCallRecord

Handler = Callable[[LLMRequest], BaseModel]


@dataclass
class ScriptedLLM:
    """Implements StructuredLLM with per-stage handlers.

    `extract` maps a document *filename* to an output model, an LLMError to raise,
    or a callable. Unlisted documents return no claims.
    """

    extract: dict[str, object] = field(default_factory=dict)
    consolidate: Handler | Exception | None = None
    recommend: Handler | Exception | None = None
    model: str = "mock-model"
    calls: list[LLMCallRecord] = field(default_factory=list)
    requests: list[LLMRequest] = field(default_factory=list)

    def complete(self, request: LLMRequest) -> BaseModel:
        self.requests.append(request)
        try:
            if request.stage == "extract":
                filename = re.search(r'filename="([^"]+)"', request.user).group(1)
                spec = self.extract.get(filename, request.output_type(claims=[]))
            else:
                spec = getattr(self, request.stage)
            if isinstance(spec, Exception):
                raise spec
            result = spec(request) if callable(spec) and not isinstance(spec, BaseModel) else spec
            self._record(request, None)
            return result
        except LLMError as exc:
            self._record(request, exc)
            raise

    def _record(self, request: LLMRequest, error: LLMError | None) -> None:
        self.calls.append(LLMCallRecord(
            stage=request.stage, document_id=request.document_id, model=self.model, served_model=self.model,
            input_tokens=len(request.user) // 4, output_tokens=100, latency_ms=1.0, attempts=1,
            success=error is None, stop_reason=None if error else "end_turn",
            error_kind=error.kind if error else None, error=error.message if error else None))


# ---------------------------------------------------------------- prompt parsing helpers

_EVIDENCE_LINE = re.compile(r"^(E\d+) \| (D\d+) [^|]+\| [A-Z]+ \| [A-Z]+ \| (.+?) \| (?:quote|fact):", re.M)
_METRIC_LINE = re.compile(r"^(M\d+) \(evidence (E\d+),", re.M)
_OPPORTUNITY = re.compile(r'<opportunity id="(O\d+)">\nTitle: (.*?)\n(.*?)</opportunity>', re.S)


def evidence_ids_by_claim(prompt: str) -> dict[str, str]:
    return {claim: eid for eid, _, claim in _EVIDENCE_LINE.findall(prompt)}


def metric_ids_by_evidence(prompt: str) -> dict[str, str]:
    return {eid: mid for mid, eid in _METRIC_LINE.findall(prompt)}


def opportunities_in(prompt: str) -> dict[str, tuple[str, list[str]]]:
    """opportunity title -> (id, evidence IDs shown in its block)."""
    return {title: (oid, [m[0] for m in _EVIDENCE_LINE.findall(body)])
            for oid, title, body in _OPPORTUNITY.findall(prompt)}
