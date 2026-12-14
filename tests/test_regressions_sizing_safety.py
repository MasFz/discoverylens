"""Sizing safety regressions from live baselines 1 and 2.

Baseline 2 produced two arithmetically correct but semantically wrong figures:
- a total payment volume multiplied by the handling time of a subgroup, stated as
  a lower bound ("can take 20 minutes or more"), while an observed mean handling
  time existed in the same opportunity but was not assigned by the model;
- a reported exception count used as monthly volume while an observed count for
  the same month (a log the model labeled as "rows") was not reconciled with it.

The fixtures hold the real metrics, consolidated contexts and proposed roles of
those runs. Code-owned metadata (statistic, stated bound) is re-derived here with
the current code, exactly as verification would.
"""

import json
from pathlib import Path

import pytest

from discoverylens.compare import compare_all
from discoverylens.models import Metric, RoleAssignment, SizingResult
from discoverylens.presentation import impact_text
from discoverylens.sizing import size_opportunity
from discoverylens.text import describe_sizing, missing_input_question
from discoverylens.verify import FACT_STATISTIC, stated_bound

CASES = json.loads((Path(__file__).parent / "fixtures" / "live_baselines.json").read_text())["cases"]


def load(case: str, **overrides: dict) -> dict[str, Metric]:
    metrics = {}
    for item in CASES[case]["metrics"]:
        data = {**item["metric"], **overrides.get(item["metric"]["id"], {})}
        data["statistic"] = FACT_STATISTIC.get(item["fact_kind"]) if item["fact_kind"] else None
        data["bound"] = stated_bound(item["quote"]) if item["quote"] else None
        metrics[data["id"]] = Metric(**data)
    return metrics


def size(metrics: dict[str, Metric], roles, rate=None) -> SizingResult:
    return size_opportunity([RoleAssignment(metric_id=i, role=r) for i, r in roles], metrics,
                            compare_all(list(metrics.values())), rate)


def real_roles(case: str):
    return [tuple(x) for x in CASES[case]["proposed_roles"]]


def no_impact(r: SizingResult) -> bool:
    return r.impact is None and r.status != "SIZED"


# ---------------------------------------------------------------- the two wrong figures of baseline 2

def test_finance_baseline2_does_not_produce_383_hours_or_18400():
    assert CASES["baseline2_O01"]["impact_hours"] == pytest.approx(383.333, abs=1e-3)  # what baseline 2 showed
    r = size(load("baseline2_O01"), real_roles("baseline2_O01"))
    assert no_impact(r) and r.status == "NEEDS_INFORMATION"
    assert any(n.startswith("Rejected input: M024 is a lower bound") for n in r.notes)
    # The observed mean the model did not assign is pointed out, not silently used.
    assert any("did not assign" in n and "M021 = 6.5" in n for n in r.notes)


def test_operations_baseline2_does_not_produce_195_hours():
    assert CASES["baseline2_O02"]["impact_hours"] == 195
    r = size(load("baseline2_O02"), real_roles("baseline2_O02"))
    assert no_impact(r) and (r.status, r.block) == ("NEEDS_INFORMATION", "UNRECONCILED_INPUTS")
    note = next(n for n in r.notes if "could not be reconciled" in n)
    assert "M030 = 260" in note and "M035 = 112" in note
    assert "not proposed by the model but eligible" in note
    assert any(m.startswith("Which value is right for MONTHLY_VOLUME") for m in r.missing_inputs)
    question = missing_input_question(r.missing_inputs[0])
    assert question.startswith("Which value is right for monthly volume of items handled, and how is each counted:")
    assert question.endswith("?") and not question.endswith(".?") and "Can you provide" not in question


def test_inventory_baseline2_single_source_estimate_is_preserved():
    r = size(load("baseline2_O04"), real_roles("baseline2_O04"))
    assert r.status == "SIZED" and r.impact.hours_per_month == 32 and r.impact.cost_per_month is None
    assert r.impact.single_source


def test_hr_baseline2_stays_unquantified():
    r = size(load("baseline2_O03"), real_roles("baseline2_O03"))
    assert no_impact(r) and r.block == "MISSING_INPUTS"


# ---------------------------------------------------------------- legitimate sizing still works

# What a consistent consolidation would state for the two monthly payment volumes.
_PAYMENTS = dict(unit="customer payments per month", scope="all customer payments", process="cash application",
                 population="customer payments")


def test_finance_sizes_124_58_hours_and_5980_with_supported_inputs_among_real_metrics():
    metrics = load("baseline2_O01", M006={**_PAYMENTS, "period_reference": "2026-07 to 2026-09"},
                   M026={**_PAYMENTS, "period_reference": "Q3 2026"})
    r = size(metrics, [("M006", "MONTHLY_VOLUME"), ("M021", "MINUTES_PER_ITEM"), ("M028", "HOURLY_RATE")])
    assert r.status == "SIZED", r.notes
    assert r.impact.hours_per_month == pytest.approx(124.5833, abs=1e-3)
    assert r.impact.cost_per_month == pytest.approx(5980.0)
    assert [i.metric_id for i in r.impact.inputs] == ["M006", "M021"]
    assert r.impact.inputs[0].corroborated  # 1,200 reported per month is consistent with 1,150 observed


def test_unrelated_metrics_in_the_opportunity_do_not_block_sizing():
    # The same real opportunity holds time-study sample counts for one month, min/max handling times,
    # counts for other periods and a lower-bound time: none of them competes with the chosen inputs.
    metrics = load("baseline2_O01", M006={**_PAYMENTS, "period_reference": "2026-07 to 2026-09"},
                   M026={**_PAYMENTS, "period_reference": "Q3 2026"})
    assert {"M015", "M022", "M023", "M024", "M025"} <= metrics.keys()
    r = size(metrics, [("M006", "MONTHLY_VOLUME"), ("M021", "MINUTES_PER_ITEM")])
    assert r.status == "SIZED" and not any("reconciled" in n for n in r.notes)


# ---------------------------------------------------------------- generic rules

def _volume(f, id, value, **kw):
    return f(id, value, **{"measure": "count", "unit": "orders per month", "population": "orders", **kw})


def _minutes(f, id, value, **kw):
    return f(id, value, **{"measure": "effort_time", "unit": "minutes per order", "population": "orders", **kw})


def _size(ms, roles):
    return size({m.id: m for m in ms}, roles)


def test_total_volume_times_subgroup_handling_time_is_blocked(metric_factory):
    ms = [_volume(metric_factory, "V", 1000, document_id="D01"),
          _minutes(metric_factory, "T", 20, document_id="D02", population="orders with no reference")]
    r = _size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert no_impact(r) and r.block == "INCOMPATIBLE_INPUTS"
    assert "may be a subgroup" in r.notes[-1]


def test_lower_bound_is_never_used_as_typical_handling_time(metric_factory):
    bound = _minutes(metric_factory, "B", 20, document_id="D02", bound="lower")
    mean = _minutes(metric_factory, "T", 6.5, document_id="D01", statistic="mean", precision="exact",
                    label="OBSERVED")
    r = _size([_volume(metric_factory, "V", 1000, document_id="D01"), bound, mean],
              [("V", "MONTHLY_VOLUME"), ("B", "MINUTES_PER_ITEM"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "SIZED" and r.impact.inputs[1].metric_id == "T"
    assert any("B is a lower bound" in n for n in r.notes)
    alone = _size([_volume(metric_factory, "V", 1000), bound], [("V", "MONTHLY_VOLUME"), ("B", "MINUTES_PER_ITEM")])
    assert no_impact(alone)


@pytest.mark.parametrize("quote,bound", [
    ("The ones with no reference can take 20 minutes or more, especially if", "lower"),
    ("It takes at least 3 days.", "lower"),
    ("We handle up to 40 a day.", "upper"),
    ("Each one takes about 45 minutes of buyer time to sort out", None),
    ("Keeping 5 records up to date takes time.", None),
])
def test_stated_bound_detection(quote, bound):
    assert stated_bound(quote) == bound


def test_observed_metric_omitted_by_the_model_is_considered(metric_factory):
    reported = _volume(metric_factory, "V1", 260, document_id="D01", unit="orders", period_reference="May 2026")
    observed = _volume(metric_factory, "V2", 112, document_id="D02", unit="log rows", period_reference="May 2026",
                       statistic="count", precision="exact", label="OBSERVED")
    r = _size([reported, observed, _minutes(metric_factory, "T", 45, period_reference=None)],
              [("V1", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert no_impact(r) and r.block == "UNRECONCILED_INPUTS"


def test_reported_estimate_without_rivals_is_a_legitimate_single_source_estimate(metric_factory):
    r = _size([_volume(metric_factory, "V", 260, unit="orders", period_reference="May 2026"),
               _minutes(metric_factory, "T", 45, period_reference=None),  # interview estimate, no period
               metric_factory("X", 3, measure="count", unit="orders per working day", period_reference="May 2026"),
               metric_factory("Y", 14000, measure="count", unit="orders", period_reference="2025")],
              [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert r.status == "SIZED" and r.impact.hours_per_month == 195 and r.impact.single_source


def test_two_observed_inputs_from_non_overlapping_periods_are_blocked(metric_factory):
    ms = [_volume(metric_factory, "V", 1150, period_reference="2026-07 to 2026-09", statistic="mean",
                  precision="exact", label="OBSERVED"),
          _minutes(metric_factory, "T", 6.5, period_reference="March 2025", statistic="mean",
                   precision="exact", label="OBSERVED")]
    r = _size(ms, [("V", "MONTHLY_VOLUME"), ("T", "MINUTES_PER_ITEM")])
    assert no_impact(r) and r.block == "INCOMPATIBLE_INPUTS" and "do not overlap" in r.notes[-1]


def test_true_contradiction_with_consistent_labels_is_still_conflicting_evidence():
    same = dict(unit="supplier exceptions", scope="both plants", process="supplier exception handling",
                population="supplier exceptions")
    metrics = load("baseline2_O02", M030=same, M035=same)
    r = size(metrics, real_roles("baseline2_O02"))
    assert r.status == "CONFLICTING_EVIDENCE" and no_impact(r)
    assert [(c.metric_a, c.metric_b) for c in r.conflicting_comparisons] == [("M030", "M035")]


def test_baseline1_mean_min_max_are_still_not_contradictions():
    metrics = load("baseline1_O03")
    assert not [c for c in compare_all(list(metrics.values())) if c.outcome == "CONTRADICTION"]


# ---------------------------------------------------------------- presentation of a blocked calculation

@pytest.mark.parametrize("block,phrase", [("UNRECONCILED_INPUTS", "could not be reconciled"),
                                          ("INCOMPATIBLE_INPUTS", "same items or period")])
def test_blocked_sizing_is_never_presented_as_a_calculation(block, phrase):
    from discoverylens.models import Opportunity
    sizing = SizingResult(status="NEEDS_INFORMATION", impact=None, missing_inputs=["Confirm the volume."],
                          conflicting_comparisons=[], notes=[], block=block)
    opp = Opportunity(id="O01", title="t", summary="s", evidence_ids=[], document_ids=[], corroborated=False,
                      metrics=[], comparisons=[], sizing=sizing, missing_information=[], follow_up_questions=[],
                      recommendation=None)
    assert phrase in describe_sizing(sizing) and "hours" not in describe_sizing(sizing)
    assert impact_text(opp).startswith("Not quantified")
