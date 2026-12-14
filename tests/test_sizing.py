import math

import pytest

from discoverylens.compare import compare_all
from discoverylens.models import RoleAssignment
from discoverylens.sizing import size_opportunity


def volume(factory, id, value, **kw):
    return factory(id, value, measure="count", unit="payments per month", **kw)


def minutes(factory, id, value, **kw):
    return factory(id, value, measure="effort_time", unit="minutes per payment", **kw)


def rate(factory, id, value, **kw):
    return factory(id, value, measure="currency_rate", unit="USD per hour", **kw)


def size(metrics, roles, user_rate=None, comparisons=None):
    by_id = {m.id: m for m in metrics}
    comps = compare_all(metrics) if comparisons is None else comparisons
    return size_opportunity([RoleAssignment(metric_id=i, role=r) for i, r in roles], by_id, comps, user_rate)


def test_volume_times_handling_time_with_evidence_rate(metric_factory):
    ms = [volume(metric_factory, "V", 1150, precision="exact", label="OBSERVED", document_id="D01"),
          minutes(metric_factory, "T", 6.5, precision="exact", label="OBSERVED", document_id="D01"),
          rate(metric_factory, "R", 48, document_id="D02")]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM"), ("R", "HOURLY_RATE")])
    assert r.status == "SIZED"
    assert r.impact.hours_per_month == pytest.approx(1150 * 6.5 / 60)
    assert r.impact.cost_per_month == pytest.approx(5980.0)
    assert r.impact.rate_input.label == "REPORTED"


def test_no_rate_means_no_cost(metric_factory):
    ms = [volume(metric_factory, "V", 640), minutes(metric_factory, "T", 12, document_id="D02")]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "SIZED" and r.impact.hours_per_month == 128 and r.impact.cost_per_month is None


def test_user_rate_is_labeled_as_assumption_and_overrides_evidence(metric_factory):
    ms = [volume(metric_factory, "V", 600), minutes(metric_factory, "T", 10), rate(metric_factory, "R", 48)]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM"), ("R", "HOURLY_RATE")], user_rate=50)
    assert r.impact.cost_per_month == 5000
    assert r.impact.rate_input.label == "USER_ASSUMPTION" and r.impact.rate_input.metric_id is None


@pytest.mark.parametrize("bad_rate", [0, -10, math.nan, math.inf])
def test_invalid_user_rate_is_ignored(metric_factory, bad_rate):
    ms = [volume(metric_factory, "V", 600), minutes(metric_factory, "T", 10)]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")], user_rate=bad_rate)
    assert r.impact.cost_per_month is None and any("invalid user hourly rate" in n for n in r.notes)


def test_single_source_people_times_effort_is_sized_and_labeled(metric_factory):
    people = metric_factory("P", 2, measure="headcount", unit="planners", document_id="D05")
    hours = metric_factory("H", 16, measure="effort_time", unit="hours per planner per month", document_id="D05")
    r = size([people, hours], [("P", "PEOPLE"), ("H", "HOURS_PER_PERSON_PER_MONTH")])
    assert r.status == "SIZED"
    assert r.impact.pattern == "PEOPLE_X_EFFORT" and r.impact.hours_per_month == 32
    assert r.impact.single_source is True
    assert any("Single-source" in n for n in r.notes)
    assert all(i.label == "REPORTED" and not i.corroborated for i in r.impact.inputs)


def test_observed_preferred_and_corroboration_recorded(metric_factory):
    reported = volume(metric_factory, "V1", 1200, document_id="D03", period_reference="Q3 2026")
    observed = volume(metric_factory, "V2", 1150, precision="exact", label="OBSERVED", document_id="D01",
                      period_reference="Q3 2026")
    t = minutes(metric_factory, "T", 6.5, label="OBSERVED", precision="exact", document_id="D01",
                period_reference="Q3 2026")
    r = size([reported, observed, t], [("V1", "MONTHLY_VOLUME"), ("V2", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    vol = r.impact.inputs[0]
    assert vol.metric_id == "V2" and vol.corroborated and vol.source_documents == ["D01", "D03"]
    assert r.impact.single_source is False


def test_contradiction_blocks_sizing(metric_factory):
    ms = [volume(metric_factory, "V1", 260), volume(metric_factory, "V2", 112, precision="exact", label="OBSERVED"),
          minutes(metric_factory, "T", 45)]
    r = size(ms, [("V1", "MONTHLY_VOLUME"), ("V2", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "CONFLICTING_EVIDENCE" and r.impact is None
    assert len(r.conflicting_comparisons) == 1
    assert "MONTHLY_VOLUME" in r.missing_inputs[0]


def test_contradiction_with_unassigned_metric_still_blocks(metric_factory):
    v1, v2 = volume(metric_factory, "V1", 260), volume(metric_factory, "V2", 112, precision="exact")
    r = size([v1, v2, minutes(metric_factory, "T", 45)], [("V2", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "CONFLICTING_EVIDENCE"


def test_not_comparable_metrics_do_not_block(metric_factory):
    v = volume(metric_factory, "V", 1150, label="OBSERVED", precision="exact")
    annual = metric_factory("Y", 14000, measure="count", unit="payments per year", period_reference="2025")
    r = size([v, annual, minutes(metric_factory, "T", 6.5)], [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "SIZED"


def test_missing_inputs_give_needs_information(metric_factory):
    r = size([volume(metric_factory, "V", 100)], [("V", "MONTHLY_VOLUME")])
    assert r.status == "NEEDS_INFORMATION" and r.missing_inputs == ["MINUTES_PER_ITEM"]
    r = size([], [])
    assert r.status == "NEEDS_INFORMATION" and len(r.missing_inputs) == 2


@pytest.mark.parametrize("bad_value", [-5, math.nan, math.inf])
def test_invalid_values_are_rejected_as_inputs(metric_factory, bad_value):
    ms = [volume(metric_factory, "V", bad_value), minutes(metric_factory, "T", 5)]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")], comparisons=[])
    assert r.status == "NEEDS_INFORMATION" and any("invalid value" in n for n in r.notes)


@pytest.mark.parametrize("role,measure,unit", [
    ("MONTHLY_VOLUME", "count", "payments per year"),        # wrong period
    ("MINUTES_PER_ITEM", "elapsed_time", "minutes per item"), # cycle time is not effort
    ("MINUTES_PER_ITEM", "effort_time", "hours per item"),    # wrong time unit
    ("HOURLY_RATE", "currency_rate", "USD per day"),
])
def test_role_mismatches_are_rejected(metric_factory, role, measure, unit):
    m = metric_factory("X", 10, measure=measure, unit=unit)
    r = size([m], [("X", role)])
    assert r.status == "NEEDS_INFORMATION" and any("Rejected input" in n for n in r.notes)


def test_unknown_metric_assignment_is_ignored(metric_factory):
    r = size([], [("NOPE", "MONTHLY_VOLUME")])
    assert any("unknown metric" in n for n in r.notes)


def test_contradicting_rates_block_cost_but_not_hours(metric_factory):
    ms = [volume(metric_factory, "V", 600), minutes(metric_factory, "T", 10),
          rate(metric_factory, "R1", 48), rate(metric_factory, "R2", 90)]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM"), ("R1", "HOURLY_RATE"), ("R2", "HOURLY_RATE")])
    assert r.status == "SIZED" and r.impact.cost_per_month is None


def test_overflowing_inputs_are_blocked(metric_factory):
    ms = [volume(metric_factory, "V", 1e308), minutes(metric_factory, "T", 1e308)]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")], comparisons=[])
    assert r.status == "NEEDS_INFORMATION" and r.impact is None


def test_zero_volume_is_a_legitimate_observation(metric_factory):
    ms = [volume(metric_factory, "V", 0, precision="exact", label="OBSERVED"), minutes(metric_factory, "T", 5)]
    r = size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")], comparisons=[])
    assert r.status == "SIZED" and r.impact.hours_per_month == 0


@pytest.mark.parametrize("role,metric_kwargs", [
    ("MINUTES_PER_ITEM", dict(measure="effort_time", unit="minutes per item")),
    ("HOURLY_RATE", dict(measure="currency_rate", unit="USD per hour")),
])
def test_zero_is_rejected_where_it_signals_bad_data(metric_factory, role, metric_kwargs):
    m = metric_factory("X", 0, **metric_kwargs)
    r = size([m], [("X", role)], comparisons=[])
    assert any("invalid value" in n for n in r.notes)


def test_preference_never_picks_across_incomparable_contexts(metric_factory):
    reported = volume(metric_factory, "V1", 1200, period_reference="Q3 2026")
    observed_other_period = volume(metric_factory, "V2", 900, precision="exact", label="OBSERVED",
                                   period_reference="Q1 2025")
    r = size([reported, observed_other_period, minutes(metric_factory, "T", 6)],
             [("V1", "MONTHLY_VOLUME"), ("V2", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "NEEDS_INFORMATION" and r.impact is None
    assert "MONTHLY_VOLUME" in r.missing_inputs[0]
    assert any("could not be reconciled" in n and "period_reference" in n for n in r.notes)


def test_unknown_context_candidates_are_not_auto_selected(metric_factory):
    a = volume(metric_factory, "V1", 1200, scope=None)
    b = volume(metric_factory, "V2", 1150, precision="exact", label="OBSERVED", scope=None)
    r = size([a, b, minutes(metric_factory, "T", 6)],
             [("V1", "MONTHLY_VOLUME"), ("V2", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "NEEDS_INFORMATION"
