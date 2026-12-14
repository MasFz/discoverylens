"""Regressions for failures observed in the first live baseline run.

The fixtures reproduce the metric contexts the model actually produced (copied
from the baseline run result), so these failures are reproduced without any API
call. Names and values are generic where the scenario is not essential.
"""

import pytest

from discoverylens.compare import (
    compare_all,
    compare_metrics,
    period_months,
    single_calendar_month,
)
from discoverylens.models import Metric, RoleAssignment
from discoverylens.sizing import size_opportunity
from discoverylens.text import missing_input_question

# Baseline: three statistics of one spreadsheet column, with identical context.
_COLUMN = dict(document_id="D08", label="OBSERVED", precision="exact", measure="elapsed_time", unit="days",
               period_reference="September 2026", scope="Plant 1 and Plant 2", process="supplier exceptions",
               population="Resolution Days")


def column_stat(id: str, value: float, statistic: str) -> Metric:
    return Metric(id=id, evidence_id=f"E-{id}", value=value, statistic=statistic, **_COLUMN)


def size(metrics, roles):
    by_id = {m.id: m for m in metrics}
    return size_opportunity([RoleAssignment(metric_id=i, role=r) for i, r in roles], by_id, compare_all(metrics))


# ---------------------------------------------------------------- false contradictions (aggregation semantics)

def test_baseline_mean_min_max_of_one_column_are_not_contradictions():
    mean, low, high = column_stat("M048", 3.25, "mean"), column_stat("M049", 1, "min"), column_stat("M050", 7, "max")
    comparisons = compare_all([mean, low, high])
    assert [c.outcome for c in comparisons] == ["NOT_COMPARABLE"] * 3
    assert all(c.differing_dimensions == ["statistic"] for c in comparisons)


@pytest.mark.parametrize("other,value", [("min", 1.0), ("max", 7.0)])
def test_mean_versus_extreme_is_not_comparable(other, value):
    c = compare_metrics(column_stat("A", 3.25, "mean"), column_stat("B", value, other))
    assert c.outcome == "NOT_COMPARABLE" and "different aggregation" in c.explanation


def test_extreme_is_not_compared_with_a_value_of_unknown_aggregation(metric_factory):
    stated = metric_factory("T", 3, document_id="D05", **{k: v for k, v in _COLUMN.items()
                                                          if k not in ("document_id", "label", "precision")})
    assert compare_metrics(column_stat("B", 7, "max"), stated).outcome == "NOT_COMPARABLE"
    # A mean is still checked against a stated value with the same context.
    assert compare_metrics(column_stat("A", 7, "mean"), stated).outcome == "CONTRADICTION"


def test_same_statistic_in_different_documents_is_still_compared(metric_factory):
    a = metric_factory("A", 3.25, document_id="D01", statistic="mean", precision="exact")
    b = metric_factory("B", 5.0, document_id="D02", statistic="mean", precision="exact")
    assert compare_metrics(a, b).outcome == "CONTRADICTION"


# ---------------------------------------------------------------- real contradictions are kept

def test_comparable_counts_that_disagree_are_a_contradiction(metric_factory):
    stated = metric_factory("M036", 260, document_id="D05", unit="supplier exceptions")
    counted = metric_factory("M040", 112, document_id="D08", unit="supplier exceptions", statistic="count",
                             precision="exact", label="OBSERVED")
    c = compare_metrics(stated, counted)
    assert c.outcome == "CONTRADICTION" and c.relative_difference == pytest.approx(148 / 260)


def test_contradictory_statements_within_one_document_are_detected(metric_factory):
    first = metric_factory("A", 260, document_id="D05", evidence_id="E1")
    later = metric_factory("B", 120, document_id="D05", evidence_id="E2")
    assert [c.outcome for c in compare_all([first, later])] == ["CONTRADICTION"]


@pytest.mark.parametrize("field,a,b", [
    ("period_reference", "September 2026", "August 2026"),
    ("period_reference", "Q3 2026", "Q3 2026 monthly average"),
    ("unit", "supplier exceptions", "supplier exceptions per working day"),
])
def test_different_periods_or_units_are_not_comparable(metric_factory, field, a, b):
    c = compare_metrics(metric_factory("A", 260, **{field: a}), metric_factory("B", 112, **{field: b}))
    assert c.outcome == "NOT_COMPARABLE" and field in c.differing_dimensions


def test_shares_with_different_denominators_are_not_comparable(metric_factory):
    a = metric_factory("A", 0.33, measure="share", unit="share", denominator="new-starter access tickets")
    b = metric_factory("B", 0.10, measure="share", unit="share", denominator="all access tickets")
    c = compare_metrics(a, b)
    assert c.outcome == "NOT_COMPARABLE" and c.differing_dimensions == ["denominator"]


def test_unknown_context_never_matches(metric_factory):
    c = compare_metrics(metric_factory("A", 1150, scope=None), metric_factory("B", 1200, scope=None))
    assert c.outcome == "NOT_COMPARABLE" and c.unknown_dimensions == ["scope"]


# ---------------------------------------------------------------- period normalization

@pytest.mark.parametrize("text,months", [
    ("Q3 2026", ("2026-07", "2026-08", "2026-09")),
    ("2026-07 to 2026-09", ("2026-07", "2026-08", "2026-09")),
    ("July to September 2026", ("2026-07", "2026-08", "2026-09")),
    ("September 2026", ("2026-09",)),
    ("2026-09", ("2026-09",)),
    ("Q3 2026 monthly average", None),
    ("month-end", None),
    ("2025", None),
    (None, None),
])
def test_period_months(text, months):
    assert period_months(text) == months


def test_equivalent_periods_compare_with_the_normalization_recorded(metric_factory):
    observed = metric_factory("M006", 1150, period_reference="2026-07 to 2026-09", precision="exact",
                              label="OBSERVED", statistic="mean")
    stated = metric_factory("M032", 1200, period_reference="Q3 2026")
    c = compare_metrics(observed, stated)
    assert c.outcome == "CONSISTENT"
    assert "periods '2026-07 to 2026-09' and 'Q3 2026' both cover 2026-07 to 2026-09" in c.explanation
    # The metrics keep the wording of their sources.
    assert (observed.period_reference, stated.period_reference) == ("2026-07 to 2026-09", "Q3 2026")


# ---------------------------------------------------------------- monthly volume from a single month

def test_count_for_one_calendar_month_is_accepted_as_monthly_volume_with_a_note(metric_factory):
    ms = [metric_factory("V", 260, unit="supplier exceptions", period_reference="September 2026"),
          metric_factory("T", 45, measure="effort_time", unit="minutes per supplier exception")]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "SIZED" and r.impact.hours_per_month == pytest.approx(195)
    assert any("single calendar month 2026-09" in n for n in r.notes)
    assert single_calendar_month("September 2026") == "2026-09"


@pytest.mark.parametrize("unit,period", [
    ("supplier exceptions", "Q3 2026"),               # a quarter's count is not a monthly rate
    ("supplier exceptions", "2026-07 to 2026-09"),
    ("supplier exceptions", None),                    # period unknown
    ("exceptions per working day", "September 2026"),  # a daily rate is never a monthly volume
])
def test_counts_for_other_periods_are_not_monthly_volumes(metric_factory, unit, period):
    ms = [metric_factory("V", 260, unit=unit, period_reference=period),
          metric_factory("T", 45, measure="effort_time", unit="minutes per supplier exception")]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "NEEDS_INFORMATION" and r.impact is None
    assert any(n.startswith("Rejected input: V unit") for n in r.notes)


def test_contradicting_single_month_counts_block_sizing(metric_factory):
    ms = [metric_factory("M036", 260, document_id="D05", unit="supplier exceptions"),
          metric_factory("M040", 112, document_id="D08", unit="supplier exceptions", statistic="count",
                         precision="exact", label="OBSERVED"),
          metric_factory("M037", 45, document_id="D05", measure="effort_time",
                         unit="minutes per supplier exception")]
    r = size(ms, [("M036", "MONTHLY_VOLUME"), ("M040", "MONTHLY_VOLUME"), ("M037", "MINUTES_PER_ITEM")])
    assert r.status == "CONFLICTING_EVIDENCE" and r.impact is None
    assert [(c.metric_a, c.metric_b) for c in r.conflicting_comparisons] == [("M036", "M040")]


# ---------------------------------------------------------------- observability

def test_proposed_roles_and_selection_reasons_are_recorded(metric_factory):
    ms = [metric_factory("M006", 1150, unit="customer payments per month", period_reference="2026-07 to 2026-09",
                         precision="exact", label="OBSERVED", statistic="mean", document_id="D01"),
          metric_factory("M032", 1200, unit="customer payments per month", period_reference="Q3 2026",
                         document_id="D03"),
          metric_factory("M027", 6.5, measure="effort_time", unit="minutes per customer payment",
                         precision="exact", label="OBSERVED", statistic="mean", document_id="D01"),
          metric_factory("M030", 20, measure="elapsed_time", unit="minutes per payment", document_id="D02"),
          metric_factory("M034", 48, measure="currency_rate", unit="USD per hour", document_id="D03")]
    roles = [("M006", "MONTHLY_VOLUME"), ("M032", "MONTHLY_VOLUME"), ("M027", "MINUTES_PER_ITEM"),
             ("M030", "MINUTES_PER_ITEM"), ("M034", "HOURLY_RATE")]
    r = size(ms, roles)
    assert [(a.metric_id, a.role) for a in r.proposed_roles] == roles
    assert r.status == "SIZED"
    assert r.impact.hours_per_month == pytest.approx(124.5833, abs=1e-3)
    assert r.impact.cost_per_month == pytest.approx(5980.0)
    assert any(n.startswith("Rejected input: M030 measures 'elapsed_time'") for n in r.notes)
    assert any(n.startswith("Selected M006 = 1150 for MONTHLY_VOLUME (observed, exact, corroborated by 1 other "
                            "document(s)); preferred over M032") for n in r.notes)


def test_follow_up_question_has_no_double_article():
    q = missing_input_question("A single agreed value for MONTHLY_VOLUME (candidates describe different contexts)")
    assert q == ("Can you provide the single agreed value for monthly volume of items handled "
                 "(candidates describe different contexts)?")
