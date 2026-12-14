"""Deterministic verification of LLM-proposed claims.

Citation verification answers one question: does the cited source content exist?
- Text quotes: normalized exact substring match. The stored quote and its location
  are taken from the matched source text, never from the LLM.
- Spreadsheet facts: the fact ID must exist in the same document; the value is
  read from the profiler, and an LLM-asserted value that differs is rejected.

It does NOT establish that the claim correctly interprets the source (semantic
grounding); that is measured separately against annotated ground truth.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable

from discoverylens.models import (
    DocumentExtraction,
    Evidence,
    ExtractedClaim,
    FactReference,
    Metric,
    RejectedClaim,
    SourceDocument,
    TextLocation,
    TextReference,
    VerificationResult,
)

MIN_QUOTE_CHARS = 12
_CHAR_MAP = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
             " ": " "}
_DROPPED_CHARS = {"*", "`"}  # Markdown emphasis/code markers that models often omit when quoting
_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "hundred": 100,
}
# Profiler fact kinds -> the aggregation a numeric fact represents. Distinct
# aggregations of one column (e.g. its mean and its maximum) are not competing
# estimates of the same quantity; comparison uses this to avoid false contradictions.
FACT_STATISTIC = {
    "row_count": "count", "non_empty_count": "count", "missing_count": "count", "category_count": "count",
    "month_count": "count", "value_pattern": "count", "sum": "sum", "mean": "mean",
    "mean_rows_per_month": "mean", "min": "min", "max": "max",
}
# Conservative, English-only check for values stated as a bound rather than a typical
# value. It looks at the whole quoted span (quotes are one sentence or less), so a
# qualifier attached to another number in the same quote also marks the metric:
# the error direction is to exclude a metric from sizing, never to include one.
_LOWER_BOUND_RE = re.compile(r"\b(or more|or longer|or above|or over|at least|at a minimum|a minimum of|"
                             r"more than|upwards of|no less than)\b")
_UPPER_BOUND_RE = re.compile(r"\b(or less|or fewer|at most|up to(?! date)|no more than|a maximum of|less than)\b")


def stated_bound(quote: str) -> str | None:
    """"lower" or "upper" if the quote states its value as a bound, else None."""
    text = normalize(quote)
    if _LOWER_BOUND_RE.search(text):
        return "lower"
    if _UPPER_BOUND_RE.search(text):
        return "upper"
    return None


_NUMBER_RE = re.compile(r"(?<![\w.])\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%)?")


# ---------------------------------------------------------------- normalization

def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Normalize text and return, for each normalized character, its index in the original."""
    out: list[str] = []
    index: list[int] = []
    pending_space = False
    for i, ch in enumerate(text):
        ch = _CHAR_MAP.get(ch, ch)
        if ch in _DROPPED_CHARS:
            continue
        if ch.isspace():
            pending_space = bool(out)
            space_index = i
            continue
        if pending_space:
            out.append(" ")
            index.append(space_index)
            pending_space = False
        for c in ch.casefold():
            out.append(c)
            index.append(i)
    return "".join(out), index


def normalize(text: str) -> str:
    return normalize_with_map(text)[0]


def locate_quote(text: str, quote: str) -> tuple[TextLocation, str] | None:
    """Find a quote in text. Returns the location and the exact original matched text."""
    needle = normalize(quote)
    if not needle:
        return None
    haystack, index = normalize_with_map(text)
    start = haystack.find(needle)
    if start < 0:
        return None
    occurrences = haystack.count(needle)
    char_start = index[start]
    char_end = index[start + len(needle) - 1] + 1
    location = TextLocation(
        line_start=text.count("\n", 0, char_start) + 1,
        line_end=text.count("\n", 0, char_end - 1) + 1,
        char_start=char_start, char_end=char_end, occurrences=occurrences,
    )
    return location, text[char_start:char_end]


# ---------------------------------------------------------------- numbers

def numbers_in(text: str) -> list[float]:
    """Numbers stated in text, including small number words. Percentages yield both p and p/100."""
    values: list[float] = []
    for m in _NUMBER_RE.finditer(text):
        value = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        values.append(value)
        if m.group(3):
            values.append(value / 100)
    for word in re.findall(r"[a-z]+", text.casefold()):
        if word in _WORD_NUMBERS:
            values.append(float(_WORD_NUMBERS[word]))
    return values


def value_stated_in(value: float, text: str) -> bool:
    return any(math.isclose(value, v, rel_tol=1e-9, abs_tol=1e-9) for v in numbers_in(text))


# ---------------------------------------------------------------- verification

class _Ids:
    def __init__(self) -> None:
        self.evidence = 0
        self.metric = 0

    def next_evidence(self) -> str:
        self.evidence += 1
        return f"E{self.evidence:03d}"

    def next_metric(self) -> str:
        self.metric += 1
        return f"M{self.metric:03d}"


def _reject(doc_id: str, claim: ExtractedClaim, reason: str, detail: str) -> RejectedClaim:
    return RejectedClaim(document_id=doc_id, claim=claim.claim, reason=reason, detail=detail)


def _verify_claim(doc: SourceDocument, claim: ExtractedClaim, fact_index: dict, ids: _Ids):
    has_quote = bool(claim.quote and claim.quote.strip())
    has_fact = bool(claim.fact_id and claim.fact_id.strip())
    if has_quote and has_fact:
        return _reject(doc.id, claim, "AMBIGUOUS_REFERENCE", "Cite either a quote or a fact ID, not both.")
    if not has_quote and not has_fact:
        return _reject(doc.id, claim, "MISSING_REFERENCE", "No quote or fact ID was provided.")
    if claim.kind == "METRIC" and claim.metric is None:
        return _reject(doc.id, claim, "MISSING_METRIC", "A METRIC claim must include a metric.")
    metric = claim.metric
    if metric is not None and not math.isfinite(metric.value):
        return _reject(doc.id, claim, "INVALID_VALUE", f"Metric value is not finite: {metric.value}")

    # Provenance follows the reference, not the file format: a profiler fact is an
    # observation computed from records; quoted text (including free-text cells or
    # notes inside a workbook) is a statement someone reported.
    label = "REPORTED" if has_quote else "OBSERVED"
    precision = metric.precision if metric else None
    statistic = None
    bound = None

    if has_quote:
        if len(normalize(claim.quote)) < MIN_QUOTE_CHARS:
            return _reject(doc.id, claim, "QUOTE_TOO_SHORT", f"Quotes need at least {MIN_QUOTE_CHARS} characters.")
        found = locate_quote(doc.text, claim.quote)
        if found is None:
            return _reject(doc.id, claim, "QUOTE_NOT_FOUND", "The quote does not appear in the document.")
        location, original = found
        if metric is not None and not value_stated_in(metric.value, original):
            return _reject(doc.id, claim, "VALUE_NOT_IN_QUOTE",
                           f"The value {metric.value:g} is not stated in the quoted text.")
        reference = TextReference(document_id=doc.id, quote=original, location=location)
        value = metric.value if metric else None
        bound = stated_bound(original) if metric else None
    else:
        fact = fact_index.get(claim.fact_id)
        if fact is None:
            return _reject(doc.id, claim, "UNKNOWN_FACT", f"Fact {claim.fact_id} does not exist.")
        if fact.document_id != doc.id:
            return _reject(doc.id, claim, "FACT_DOCUMENT_MISMATCH",
                           f"Fact {fact.id} belongs to {fact.document_id}, not {doc.id}.")
        value = None
        if metric is not None:
            if isinstance(fact.value, str):  # only date bounds are non-numeric facts
                return _reject(doc.id, claim, "NON_NUMERIC_FACT", f"Fact {fact.id} is not numeric.")
            if not math.isclose(metric.value, float(fact.value), rel_tol=1e-9, abs_tol=1e-9):
                return _reject(doc.id, claim, "VALUE_MISMATCH",
                               f"Claimed {metric.value:g} but fact {fact.id} is {fact.value}.")
            value = float(fact.value)  # the profiler's value, not the model's
            precision = "exact"  # computed from data, regardless of what the model proposed
            statistic = FACT_STATISTIC.get(fact.kind)
        reference = FactReference(document_id=doc.id, fact_id=fact.id, description=fact.description,
                                  value=fact.value)

    evidence = Evidence(id=ids.next_evidence(), document_id=doc.id,
                        kind="METRIC" if metric is not None else claim.kind,
                        claim=claim.claim, label=label, reference=reference)
    metric_out = None
    if metric is not None:
        metric_out = Metric(
            id=ids.next_metric(), evidence_id=evidence.id, document_id=doc.id, label=label,
            value=value, precision=precision, measure=metric.measure, unit=metric.unit,
            period_reference=metric.period_reference, scope=metric.scope, process=metric.process,
            population=metric.population, denominator=metric.denominator,
            inferred_dimensions=list(metric.inferred_dimensions), statistic=statistic, bound=bound,
        )
    return evidence, metric_out


def verify_extractions(documents: Iterable[SourceDocument],
                       extractions: Iterable[DocumentExtraction]) -> VerificationResult:
    docs = {d.id: d for d in documents}
    fact_index = {f.id: f for d in docs.values() for f in d.facts}
    ids = _Ids()
    evidence: list[Evidence] = []
    metrics: list[Metric] = []
    rejected: list[RejectedClaim] = []
    for extraction in extractions:
        doc = docs.get(extraction.document_id)
        for claim in extraction.claims:
            if doc is None:
                rejected.append(_reject(extraction.document_id, claim, "UNKNOWN_DOCUMENT",
                                        f"Document {extraction.document_id} was not loaded."))
                continue
            result = _verify_claim(doc, claim, fact_index, ids)
            if isinstance(result, RejectedClaim):
                rejected.append(result)
            else:
                evidence.append(result[0])
                if result[1] is not None:
                    metrics.append(result[1])
    return VerificationResult(evidence=evidence, metrics=metrics, rejected=rejected)
