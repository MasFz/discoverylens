"""Deterministic current-state effort sizing.

Supported patterns:
- VOLUME_X_HANDLING_TIME: monthly volume x minutes per item / 60
- PEOPLE_X_EFFORT:        people x hours per person per month

Cost = hours x hourly rate, only when a valid rate exists (from evidence, or an
explicit user assumption, which takes precedence when supplied).

Status describes sizing readiness only:
- CONFLICTING_EVIDENCE: an input is part of a CONTRADICTION between comparable metrics.
- NEEDS_INFORMATION:    sizing is blocked; `block` says why:
    MISSING_INPUTS       no pattern has all of its inputs;
    UNRECONCILED_INPUTS  another metric that could play the same role cannot be
                         reconciled with the chosen input (not a contradiction:
                         the code cannot tell whether they describe the same thing);
    INCOMPATIBLE_INPUTS  the inputs of the formula do not describe compatible
                         periods or populations.
- SIZED:                effort calculated from eligible, compatible inputs. This does
                        not validate the business case or the recommendation.
No savings, ROI, or FTE figures are produced.

Role assignment is proposed by the LLM; this module validates it in three layers:
1. Eligibility of each metric for its role: measure, unit keywords (a heuristic),
   and what the value represents. A minimum, maximum or sum, or a value stated as
   a bound ("20 minutes or more"), is never a typical volume, time or headcount.
   A count whose unit names no period but whose stated period is exactly one
   calendar month is accepted as a monthly volume (the items in that month); a
   count for any other period is never turned into a monthly rate.
2. Competing metrics: every verified metric in the opportunity that would be
   eligible for the same role is considered, whether or not the model proposed it.
   A rival that contradicts the chosen input gives CONFLICTING_EVIDENCE; one that
   cannot be compared with it blocks sizing (UNRECONCILED_INPUTS). A rival that
   provably covers a different period is not competing. The code never swaps a
   proposed value for an unproposed one: it only refuses to choose.
3. Compatibility of the inputs with each other: their periods must overlap when
   both are known, and a per-item (or per-person) input that describes a subgroup
   cannot be multiplied by a volume (or headcount) of the whole population. The
   subgroup check is a conservative keyword heuristic on the population wording.
Every acceptance, rejection, selection and block is recorded in the notes.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence

from discoverylens.compare import (
    aggregation,
    canonical,
    compare_metrics,
    period_months,
    single_calendar_month,
)
from discoverylens.models import (
    Comparison,
    Impact,
    ImpactInput,
    Metric,
    RoleAssignment,
    SizingResult,
)

ROLE_RULES: dict[str, tuple[set[str], tuple[str, ...], bool]] = {
    # role: (allowed measures, keywords the unit must contain, zero allowed)
    # Zero is a legitimate observation for counts and effort (e.g. no items in a
    # month), but a zero handling time or hourly rate signals a data problem.
    "MONTHLY_VOLUME": ({"count"}, ("month",), True),
    "MINUTES_PER_ITEM": ({"effort_time"}, ("minute",), False),
    "PEOPLE": ({"headcount", "count"}, (), True),
    "HOURS_PER_PERSON_PER_MONTH": ({"effort_time"}, ("hour", "month"), True),
    "HOURLY_RATE": ({"currency_rate"}, ("hour",), False),
}
# What a value may represent for each role: a stated value (None) or these profiler statistics.
# Extremes, sums and stated bounds are never a typical volume, time, headcount or rate.
ROLE_AGGREGATIONS: dict[str, set[str | None]] = {
    "MONTHLY_VOLUME": {None, "count", "mean"},
    "MINUTES_PER_ITEM": {None, "mean"},
    "PEOPLE": {None, "count"},
    "HOURS_PER_PERSON_PER_MONTH": {None, "mean"},
    "HOURLY_RATE": {None, "mean"},
}
PATTERNS = (
    ("VOLUME_X_HANDLING_TIME", ("MONTHLY_VOLUME", "MINUTES_PER_ITEM"),
     "monthly volume x minutes per item / 60"),
    ("PEOPLE_X_EFFORT", ("PEOPLE", "HOURS_PER_PERSON_PER_MONTH"),
     "people x hours per person per month"),
)
_OTHER_PERIOD_WORDS = ("day", "week", "quarter", "year", "annual", "hour")
# Wording that restricts a population to a subgroup ("payments with no reference",
# "orders that ship late"). Conservative: a false match blocks sizing, never enables it.
_SUBGROUP_RE = re.compile(r"\b(with no|without|with missing|missing|only|excluding|except|where|when|whose|"
                          r"that|which)\b")
_MAX_LISTED = 4


# ---------------------------------------------------------------- 1. eligibility

def _single_month_count(metric: Metric, unit: str) -> str | None:
    """The month, if this count is the number of items in exactly one stated calendar month."""
    if metric.measure != "count" or any(w in unit for w in _OTHER_PERIOD_WORDS):
        return None
    return single_calendar_month(metric.period_reference)


def _validate(metric: Metric, role: str) -> tuple[str | None, str | None]:
    """Return (rejection reason, acceptance note). A reason means the metric cannot play the role."""
    measures, keywords, zero_ok = ROLE_RULES[role]
    if not math.isfinite(metric.value) or metric.value < 0 or (metric.value == 0 and not zero_ok):
        return f"{metric.id} has an invalid value for {role}: {metric.value}", None
    if metric.measure not in measures:
        return f"{metric.id} measures '{metric.measure}', not valid for {role}", None
    represents = aggregation(metric)
    if represents not in ROLE_AGGREGATIONS[role]:
        return f"{metric.id} is a {represents}, not a typical value for {role}", None
    unit = canonical(metric.unit) or ""
    if any(k not in unit for k in keywords):
        month = _single_month_count(metric, unit) if role == "MONTHLY_VOLUME" else None
        if month:
            return None, (f"Accepted {metric.id} ({metric.value:g} {metric.unit}, period "
                          f"'{metric.period_reference}') as MONTHLY_VOLUME: a count for the single calendar "
                          f"month {month}, not a stated recurring monthly rate.")
        return f"{metric.id} unit '{metric.unit}' does not match {role} (expects {', '.join(keywords)})", None
    return None, None


def _could_play(metric: Metric, role: str) -> bool:
    """Whether an unproposed metric is a plausible rival for a role (stricter than validation for PEOPLE,
    where any count would otherwise qualify)."""
    if role == "PEOPLE" and metric.measure != "headcount":
        return False
    return _validate(metric, role)[0] is None


def describe(m: Metric) -> str:
    context = ", ".join(x for x in (m.period_reference, m.scope) if x)
    return f"{m.id} = {m.value:g} {m.unit}" + (f" ({context})" if context else "")


# ---------------------------------------------------------------- 2. competing metrics

def _known_periods(a: Metric, b: Metric) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    ma, mb = period_months(a.period_reference), period_months(b.period_reference)
    return (ma, mb) if ma and mb else None


def _different_periods(a: Metric, b: Metric) -> bool:
    """Both periods are known calendar periods and differ (e.g. one month vs a quarter average):
    the values describe different periods, so one does not compete with the other for a role."""
    known = _known_periods(a, b)
    return bool(known) and known[0] != known[1]


def _disjoint_periods(a: Metric, b: Metric) -> bool:
    """Both periods are known and share no month: inputs from them cannot be combined."""
    known = _known_periods(a, b)
    return bool(known) and not set(known[0]) & set(known[1])


def _unreconciled(role: str, proposed: list[Metric], metrics: Mapping[str, Metric]) -> list[Comparison]:
    """Pairs (proposed candidate, other candidate or rival) for the role that cannot be compared.

    Proposed candidates must all be comparable with each other. An unproposed metric that
    could play the role must be comparable with every proposed candidate unless it provably
    covers a different period. Contradictions are handled separately (CONFLICTING_EVIDENCE).
    """
    proposed_ids = {m.id for m in proposed}
    rivals = [m for m in metrics.values() if m.id not in proposed_ids and _could_play(m, role)]
    out = []
    for i, a in enumerate(proposed):
        others = proposed[i + 1:] + [r for r in rivals if not _different_periods(a, r)]
        for b in others:
            if a.evidence_id == b.evidence_id:
                continue
            c = compare_metrics(a, b)
            if c.outcome == "NOT_COMPARABLE":
                out.append(c)
    return out


def _contradictions(proposed: list[Metric], comparisons: Sequence[Comparison]) -> list[Comparison]:
    """Contradictions involving a candidate, including with metrics the model did not assign
    (a contradiction cannot be bypassed by assigning only one side)."""
    ids = {m.id for m in proposed}
    return [c for c in comparisons if c.outcome == "CONTRADICTION" and (c.metric_a in ids or c.metric_b in ids)]


# ---------------------------------------------------------------- 3. compatibility of the inputs

def _subgroup(population: str | None) -> bool:
    return bool(population) and bool(_SUBGROUP_RE.search(canonical(population)))


def _incompatibility(first: Metric, second: Metric) -> str | None:
    """Why two formula inputs cannot be multiplied, or None. Unknown context is not an incompatibility."""
    if _disjoint_periods(first, second):
        return (f"{first.id} covers '{first.period_reference}' and {second.id} covers "
                f"'{second.period_reference}': the periods do not overlap")
    pa, pb = canonical(first.population), canonical(second.population)
    if pa and pb and pa != pb and _subgroup(first.population) != _subgroup(second.population):
        narrow, broad = (first, second) if _subgroup(first.population) else (second, first)
        return (f"{narrow.id} describes '{narrow.population}', which may be a subgroup of "
                f"'{broad.population}' ({broad.id})")
    return None


# ---------------------------------------------------------------- selection

def _preference(metric: Metric, corroboration: int) -> tuple:
    return (metric.label != "OBSERVED", metric.precision != "exact", -corroboration, metric.id)


def _support(metric: Metric, comparisons: Sequence[Comparison],
             metrics: Mapping[str, Metric]) -> list[str]:
    """Other documents whose metrics are CONSISTENT with this one."""
    docs = set()
    for c in comparisons:
        if c.outcome != "CONSISTENT" or metric.id not in (c.metric_a, c.metric_b):
            continue
        other = metrics.get(c.metric_b if c.metric_a == metric.id else c.metric_a)
        if other and other.document_id != metric.document_id:
            docs.add(other.document_id)
    return sorted(docs)


def _select(candidates: list[Metric], role: str, comparisons, metrics,
            notes: list[str] | None = None) -> tuple[ImpactInput, Metric]:
    best = min(candidates, key=lambda m: _preference(m, len(_support(m, comparisons, metrics))))
    support = _support(best, comparisons, metrics)
    if notes is not None:
        others = [m.id for m in candidates if m.id != best.id]
        why = f"{best.label.lower()}, {best.precision}" + (f", corroborated by {len(support)} other document(s)"
                                                           if support else "")
        notes.append(f"Selected {best.id} = {best.value:g} for {role} ({why})"
                     + (f"; preferred over {', '.join(others)}." if others else "."))
    return ImpactInput(role=role, value=best.value, label=best.label, metric_id=best.id,
                       source_documents=sorted({best.document_id, *support}), corroborated=bool(support)), best


# ---------------------------------------------------------------- sizing

def size_opportunity(assignments: Sequence[RoleAssignment], metrics: Mapping[str, Metric],
                     comparisons: Sequence[Comparison],
                     user_hourly_rate: float | None = None) -> SizingResult:
    result = _size(assignments, metrics, comparisons, user_hourly_rate)
    return result.model_copy(update={"proposed_roles": list(assignments)})


def _blocked(block: str, missing: list[str], notes: list[str]) -> SizingResult:
    return SizingResult(status="NEEDS_INFORMATION", impact=None, missing_inputs=missing,
                        conflicting_comparisons=[], notes=notes, block=block)


def _listing(ms: list[Metric]) -> str:
    shown = "; ".join(describe(m) for m in ms[:_MAX_LISTED])
    return shown + (f"; and {len(ms) - _MAX_LISTED} more" if len(ms) > _MAX_LISTED else "")


def _size(assignments: Sequence[RoleAssignment], metrics: Mapping[str, Metric],
          comparisons: Sequence[Comparison], user_hourly_rate: float | None) -> SizingResult:
    notes: list[str] = []
    candidates: dict[str, list[Metric]] = {role: [] for role in ROLE_RULES}
    for a in assignments:
        metric = metrics.get(a.metric_id)
        if metric is None:
            notes.append(f"Ignored assignment to unknown metric {a.metric_id}.")
            continue
        reason, accepted = _validate(metric, a.role)
        if reason:
            notes.append(f"Rejected input: {reason}.")
            continue
        if accepted:
            notes.append(accepted)
        if metric not in candidates[a.role]:
            candidates[a.role].append(metric)

    complete = [p for p in PATTERNS if all(candidates[r] for r in p[1])]
    roles_in_scope = complete[0][1] if complete else tuple(
        r for r in candidates if candidates[r] and r != "HOURLY_RATE")
    conflicting = [c for r in roles_in_scope for c in _contradictions(candidates[r], comparisons)]
    conflicting = list({(c.metric_a, c.metric_b): c for c in conflicting}.values())

    if conflicting:
        conflicted_roles = [r for r in roles_in_scope if _contradictions(candidates[r], comparisons)]
        missing = [f"Agreed value for {r} (sources contradict each other)" for r in conflicted_roles]
        if not complete:
            missing += _missing_roles(candidates)
        return SizingResult(status="CONFLICTING_EVIDENCE", impact=None, missing_inputs=missing,
                            conflicting_comparisons=conflicting, notes=notes)

    if not complete:
        missing = _missing_roles(candidates)
        # Point at eligible values the model did not assign, without using them: choosing an
        # input the model did not propose would be a semantic decision the code cannot make.
        for r in ROLE_RULES:
            unassigned = [m for m in metrics.values() if _could_play(m, r)]
            if r != "HOURLY_RATE" and not candidates[r] and unassigned and any(r in x for x in missing):
                notes.append(f"Not used for {r} because the model did not assign it (needs confirmation): "
                             f"{_listing(unassigned)}.")
        return _blocked("MISSING_INPUTS", missing, notes)

    pattern, roles, formula = complete[0]
    unreconciled = {r: _unreconciled(r, candidates[r], metrics) for r in roles}
    blocked_roles = [r for r in roles if unreconciled[r]]
    if blocked_roles:
        missing = []
        for r in blocked_roles:
            involved = [metrics[i] for i in dict.fromkeys(
                x for c in unreconciled[r] for x in (c.metric_a, c.metric_b))]
            proposed_ids = {m.id for m in candidates[r]}
            not_proposed = [m.id for m in involved if m.id not in proposed_ids]
            reasons = "; ".join(f"{c.metric_a} vs {c.metric_b}: {c.explanation.removeprefix('Not comparable: ').rstrip('.')}"
                                for c in unreconciled[r][:_MAX_LISTED])
            notes.append(f"{r} not calculated: these values could not be reconciled (they may describe "
                         f"different things, or the same thing differently): {_listing(involved)}. "
                         f"Why they are not comparable: {reasons}"
                         + (f" {', '.join(not_proposed)} not proposed by the model but eligible for the role."
                            if not_proposed else ""))
            missing.append(f"Which value is right for {r}, and how is each counted: {_listing(involved)}?")
        return _blocked("UNRECONCILED_INPUTS", missing, notes)

    if _unreconciled("HOURLY_RATE", candidates["HOURLY_RATE"], metrics):
        notes.append("Hourly rate candidates are not comparable; cost not calculated from evidence.")
        candidates["HOURLY_RATE"] = []
    selected = [_select(candidates[r], r, comparisons, metrics, notes) for r in roles]
    inputs = [i for i, _ in selected]
    problem = _incompatibility(selected[0][1], selected[1][1])
    if problem:
        notes.append(f"Not calculated: the formula inputs are not compatible: {problem}.")
        return _blocked("INCOMPATIBLE_INPUTS",
                        [f"Confirm that {roles[0]} and {roles[1]} describe the same items and period "
                         f"({problem})."], notes)

    hours = inputs[0].value * inputs[1].value / 60 if pattern == "VOLUME_X_HANDLING_TIME" \
        else inputs[0].value * inputs[1].value
    if not math.isfinite(hours):
        notes.append("Calculated hours are not a finite number; sizing blocked.")
        return _blocked("INCOMPATIBLE_INPUTS", ["Plausible values for the sizing inputs"], notes)

    rate_input = _rate(candidates["HOURLY_RATE"], user_hourly_rate, _contradictions(candidates["HOURLY_RATE"], comparisons),
                       comparisons, metrics, notes)
    cost = hours * rate_input.value if rate_input else None
    single_source = len({d for i in inputs for d in i.source_documents}) == 1
    if single_source:
        notes.append("Single-source estimate: all sizing inputs come from one document.")
    for i in inputs:
        if i.label == "REPORTED" and not i.corroborated:
            notes.append(f"{i.role} is a reported value not corroborated by another source.")

    impact = Impact(pattern=pattern, formula=formula, hours_per_month=hours, cost_per_month=cost,
                    inputs=inputs, rate_input=rate_input, single_source=single_source)
    return SizingResult(status="SIZED", impact=impact, missing_inputs=[], conflicting_comparisons=[], notes=notes)


def _missing_roles(candidates: dict[str, list[Metric]]) -> list[str]:
    present = {r for r, ms in candidates.items() if ms}
    best = max(PATTERNS, key=lambda p: sum(r in present for r in p[1]))
    if not any(r in present for r in best[1]):
        return [f"{' and '.join(p[1])} (for {p[2]})" for p in PATTERNS]
    return [r for r in best[1] if r not in present]


def _rate(candidates: list[Metric], user_rate: float | None, conflicts: list[Comparison],
          comparisons, metrics, notes: list[str]) -> ImpactInput | None:
    if user_rate is not None:
        if math.isfinite(user_rate) and user_rate > 0:
            if candidates:
                notes.append("User-supplied hourly rate used instead of the rate found in evidence.")
            return ImpactInput(role="HOURLY_RATE", value=float(user_rate), label="USER_ASSUMPTION",
                               metric_id=None, source_documents=[], corroborated=False)
        notes.append(f"Ignored invalid user hourly rate: {user_rate}.")
    if not candidates:
        return None
    if conflicts:
        notes.append("Hourly rates in the evidence contradict each other; cost not calculated.")
        return None
    return _select(candidates, "HOURLY_RATE", comparisons, metrics, notes)[0]
