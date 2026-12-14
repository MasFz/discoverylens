import math

import pytest

from discoverylens.compare import compare_all, compare_metrics, is_unknown, relative_difference


def test_approximate_values_within_tolerance_are_consistent(metric_factory):
    c = compare_metrics(metric_factory("M1", 1200), metric_factory("M2", 1150, precision="exact", label="OBSERVED"))
    assert c.outcome == "CONSISTENT"
    assert c.relative_difference == pytest.approx(50 / 1200)


def test_genuine_contradiction_with_identical_context(metric_factory):
    c = compare_metrics(metric_factory("M1", 260), metric_factory("M2", 112, precision="exact"))
    assert c.outcome == "CONTRADICTION" and c.differing_dimensions == [] and c.unknown_dimensions == []


def test_exact_counts_compare_exactly(metric_factory):
    a = metric_factory("M1", 112, precision="exact")
    assert compare_metrics(a, metric_factory("M2", 112, precision="exact")).outcome == "CONSISTENT"
    c = compare_metrics(a, metric_factory("M3", 113, precision="exact"))
    assert c.outcome == "CONTRADICTION" and c.tolerance_used == 0.0


def test_tolerance_boundary_and_configuration(metric_factory):
    a, b = metric_factory("M1", 100), metric_factory("M2", 85)  # exactly 15%
    assert compare_metrics(a, b).outcome == "CONSISTENT"
    assert compare_metrics(a, b, tolerance=0.10).outcome == "CONTRADICTION"
    with pytest.raises(ValueError):
        compare_metrics(a, b, tolerance=1.5)


@pytest.mark.parametrize("dimension,other", [
    ("period_reference", "2025 annual total"),
    ("scope", "Plant 1"),
    ("unit", "items per working day"),
    ("measure", "elapsed_time"),
    ("process", "returns"),
    ("population", "invoice lines"),
])
def test_any_differing_dimension_is_not_comparable(metric_factory, dimension, other):
    c = compare_metrics(metric_factory("M1", 100), metric_factory("M2", 10, **{dimension: other}))
    assert c.outcome == "NOT_COMPARABLE" and c.differing_dimensions == [dimension]


@pytest.mark.parametrize("unknown", [None, "", "unspecified", "Unknown", "unspecified (procedure from 2024)", "N/A"])
def test_unknown_context_never_matches_even_when_both_sides_unknown(metric_factory, unknown):
    a = metric_factory("M1", 260, period_reference=unknown)
    b = metric_factory("M2", 112, period_reference=unknown)
    c = compare_metrics(a, b)
    assert c.outcome == "NOT_COMPARABLE" and c.unknown_dimensions == ["period_reference"]


def test_shares_also_require_a_known_matching_denominator(metric_factory):
    a = metric_factory("M1", 0.12, measure="share", unit="share", denominator="invoices")
    assert compare_metrics(a, metric_factory("M2", 0.06, measure="share", unit="share",
                                             denominator="invoice lines")).outcome == "NOT_COMPARABLE"
    assert compare_metrics(a, metric_factory("M3", 0.12, measure="share", unit="share")).unknown_dimensions == ["denominator"]
    assert compare_metrics(a, metric_factory("M4", 0.5, measure="share", unit="share",
                                             denominator="Invoices")).outcome == "CONTRADICTION"


def test_context_text_is_canonicalized_for_case_and_whitespace(metric_factory):
    c = compare_metrics(metric_factory("M1", 100), metric_factory("M2", 100, scope="  ALL   Sites. "))
    assert c.outcome == "CONSISTENT"


def test_zero_and_non_finite_values(metric_factory):
    assert relative_difference(0, 0) == 0.0
    assert relative_difference(0, 5) == 1.0
    assert compare_metrics(metric_factory("M1", 0), metric_factory("M2", 0)).outcome == "CONSISTENT"
    assert compare_metrics(metric_factory("M1", 0), metric_factory("M2", 3)).outcome == "CONTRADICTION"
    c = compare_metrics(metric_factory("M1", math.inf), metric_factory("M2", 3))
    assert c.outcome == "NOT_COMPARABLE"


def test_self_comparison_is_an_error(metric_factory):
    m = metric_factory("M1", 1)
    with pytest.raises(ValueError):
        compare_metrics(m, m)


def test_compare_all_skips_metrics_from_the_same_evidence(metric_factory):
    ms = [metric_factory("M1", 1, evidence_id="E1"), metric_factory("M2", 2, evidence_id="E1"),
          metric_factory("M3", 3, evidence_id="E2")]
    pairs = {(c.metric_a, c.metric_b) for c in compare_all(ms)}
    assert pairs == {("M1", "M3"), ("M2", "M3")}


def test_is_unknown():
    assert is_unknown(None) and is_unknown(" Unspecified ") and not is_unknown("September 2026")
