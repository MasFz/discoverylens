"""Deterministic metric comparability and contradiction detection.

Two metrics are compared only when every context dimension is known and equal
after light text canonicalization. Unknown context never counts as matching.
No unit or period conversion is performed: normalizing numbers (e.g. annual to
monthly) does not make two periods semantically comparable.

Periods are compared by meaning when both parse as calendar months, quarters,
or ranges of them (e.g. "Q3 2026" and "2026-07 to 2026-09" cover the same
months); otherwise by text. The original wording is kept on the metric and the
normalization is stated in the comparison explanation.

Aggregation: values computed from spreadsheet data carry the statistic they
represent (count, sum, mean, min, max). Different statistics are never
competing estimates of the same quantity (a column's mean and its maximum do not
contradict each other), and a minimum or maximum is not compared with a value of
unknown aggregation. A value stated as a bound ("20 minutes or more") is treated
like an extreme: it is not an estimate of the typical value. Values stated in text have no statistic and are compared on
context alone, so contradictory statements are still detected, also within one
document.

Relative difference: |a - b| / max(|a|, |b|), defined as 0 when both are 0.
- exact vs exact: values must be equal (CONSISTENT) or it is a CONTRADICTION.
- otherwise: CONSISTENT if the relative difference <= tolerance (default 15%,
  a prototype assumption, not a business rule), else CONTRADICTION.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

from discoverylens.models import Comparison, Metric

DEFAULT_TOLERANCE = 0.15
CONTEXT_DIMENSIONS = ("measure", "unit", "period_reference", "scope", "process", "population")
_UNKNOWN = {"", "unknown", "unspecified", "not specified", "not stated", "n/a", "na", "none", "null", "?"}


def canonical(value: str | None) -> str | None:
    if value is None:
        return None
    return re.sub(r"\s+", " ", value.casefold()).strip(" .,;:")


def is_unknown(value: str | None) -> bool:
    c = canonical(value)
    return c is None or c in _UNKNOWN or c.startswith(("unspecified", "unknown"))


_MONTHS = {name: i for i, names in enumerate(
    (("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",),
     ("june", "jun"), ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"),
     ("october", "oct"), ("november", "nov"), ("december", "dec")), start=1) for name in names}
_RANGE_SEP = re.compile(r"\s+(?:to|through|until)\s+|\s*[-–—]\s+|\s+[-–—]\s*|\s*–\s*")


def _single_period(text: str, default_year: int | None = None) -> list[tuple[int, int]] | None:
    """Months covered by one month or quarter expression, or None if not recognized."""
    if m := re.fullmatch(r"(\d{4})-(\d{2})", text):
        year, month = int(m[1]), int(m[2])
        return [(year, month)] if 1 <= month <= 12 else None
    if m := re.fullmatch(r"([a-z]+)\.?(?:\s+(\d{4}))?", text):
        year = int(m[2]) if m[2] else default_year
        if m[1] in _MONTHS and year:
            return [(year, _MONTHS[m[1]])]
        return None
    if m := re.fullmatch(r"q([1-4])\s*-?\s*(\d{4})|(\d{4})\s*-?\s*q([1-4])", text):
        quarter, year = (int(m[1]), int(m[2])) if m[1] else (int(m[4]), int(m[3]))
        return [(year, 3 * (quarter - 1) + k) for k in (1, 2, 3)]
    return None


def period_months(value: str | None) -> tuple[str, ...] | None:
    """Calendar months a period expression covers ("2026-07", ...), or None if not recognized.

    Recognizes a month ("September 2026", "2026-09"), a quarter ("Q3 2026") and a
    range of them ("2026-07 to 2026-09", "July to September 2026"). Anything else,
    including qualified periods such as "Q3 2026 monthly average", returns None.
    """
    text = canonical(value)
    if not text:
        return None
    parts = _RANGE_SEP.split(text)
    if len(parts) == 1:
        months = _single_period(text)
    elif len(parts) == 2:
        end = _single_period(parts[1])
        start = _single_period(parts[0], default_year=end[-1][0] if end else None)
        if not (start and end) or start[0] > end[-1]:
            return None
        (y, mo), last = start[0], end[-1]
        months = []
        while (y, mo) <= last:
            months.append((y, mo))
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    else:
        return None
    return tuple(f"{y:04d}-{mo:02d}" for y, mo in months) if months else None


def single_calendar_month(value: str | None) -> str | None:
    """The month ("YYYY-MM") if the period is exactly one calendar month, else None."""
    months = period_months(value)
    return months[0] if months and len(months) == 1 else None


def _same_period(a: str | None, b: str | None) -> tuple[bool, str | None]:
    """Whether two known periods are equal, and a note when that was decided by normalization."""
    ma, mb = period_months(a), period_months(b)
    if ma and mb:
        same = ma == mb
        if same and canonical(a) != canonical(b):
            span = ma[0] if len(ma) == 1 else f"{ma[0]} to {ma[-1]}"
            return True, f"periods '{a}' and '{b}' both cover {span}"
        return same, None
    return canonical(a) == canonical(b), None


_EXTREMES = {"min", "max", "lower bound", "upper bound"}


def aggregation(m: Metric) -> str | None:
    """What a value represents: a profiler statistic, a stated bound, or None (a stated value)."""
    return m.statistic or (f"{m.bound} bound" if m.bound else None)


def _aggregation_mismatch(a: Metric, b: Metric) -> bool:
    sa, sb = aggregation(a), aggregation(b)
    if sa == sb:
        return False
    return bool(sa and sb) or bool({sa, sb} & _EXTREMES)


def relative_difference(a: float, b: float) -> float:
    if a == 0 and b == 0:
        return 0.0
    return abs(a - b) / max(abs(a), abs(b))


def _dimensions(a: Metric, b: Metric) -> tuple[str, ...]:
    if "share" in (a.measure, b.measure):
        return CONTEXT_DIMENSIONS + ("denominator",)
    return CONTEXT_DIMENSIONS


def compare_metrics(a: Metric, b: Metric, tolerance: float = DEFAULT_TOLERANCE) -> Comparison:
    if not 0 <= tolerance < 1:
        raise ValueError("tolerance must be in [0, 1)")
    if a.id == b.id:
        raise ValueError("cannot compare a metric with itself")

    normalized: list[str] = []  # context decided equal by normalization rather than identical text

    def result(outcome, explanation, differing=(), unknown=(), rel=None, tol=None) -> Comparison:
        if normalized:
            explanation += f" Normalized: {'; '.join(normalized)}."
        return Comparison(metric_a=a.id, metric_b=b.id, outcome=outcome,
                          differing_dimensions=list(differing), unknown_dimensions=list(unknown),
                          relative_difference=rel, tolerance_used=tol, explanation=explanation)

    if not (math.isfinite(a.value) and math.isfinite(b.value)):
        return result("NOT_COMPARABLE", "At least one value is not a finite number.")

    if _aggregation_mismatch(a, b):
        return result("NOT_COMPARABLE",
                      f"Not comparable: different aggregation ({aggregation(a) or 'stated value'} vs "
                      f"{aggregation(b) or 'stated value'}); these are not competing estimates of one quantity.",
                      ["statistic"])

    unknown, differing = [], []
    for dim in _dimensions(a, b):
        va, vb = getattr(a, dim), getattr(b, dim)
        if is_unknown(va) or is_unknown(vb):
            unknown.append(dim)
        elif dim == "period_reference":
            same, note = _same_period(va, vb)
            if not same:
                differing.append(dim)
            elif note:
                normalized.append(note)
        elif canonical(va) != canonical(vb):
            differing.append(dim)
    if unknown or differing:
        parts = []
        if differing:
            parts.append(f"different {', '.join(differing)}")
        if unknown:
            parts.append(f"unknown {', '.join(unknown)}")
        return result("NOT_COMPARABLE", f"Not comparable: {'; '.join(parts)}.", differing, unknown)

    rel = relative_difference(a.value, b.value)
    if a.precision == "exact" and b.precision == "exact":
        equal = math.isclose(a.value, b.value, rel_tol=0, abs_tol=1e-9)
        return result("CONSISTENT" if equal else "CONTRADICTION",
                      "Exact values are equal." if equal else
                      f"Exact values differ: {a.value:g} vs {b.value:g}.", rel=rel, tol=0.0)
    within = rel <= tolerance + 1e-12
    return result("CONSISTENT" if within else "CONTRADICTION",
                  f"{a.value:g} vs {b.value:g}: {rel:.1%} relative difference "
                  f"({'within' if within else 'outside'} {tolerance:.0%} tolerance).",
                  rel=rel, tol=tolerance)


def compare_all(metrics: Sequence[Metric], tolerance: float = DEFAULT_TOLERANCE) -> list[Comparison]:
    """Compare every pair of metrics that come from different evidence items."""
    out = []
    for i, a in enumerate(metrics):
        for b in metrics[i + 1:]:
            if a.evidence_id != b.evidence_id:
                out.append(compare_metrics(a, b, tolerance))
    return out
