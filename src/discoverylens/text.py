"""Deterministic wording shared by prompts, gate, and report.

Calculated figures are rendered here from `Impact` objects, so numbers shown to
the user never pass through model-written text.
"""

from __future__ import annotations

import re

from discoverylens.models import Impact, ImpactInput, SizingResult

ROLE_NAMES = {
    "MONTHLY_VOLUME": "monthly volume of items handled",
    "MINUTES_PER_ITEM": "staff minutes of effort per item",
    "PEOPLE": "number of people doing the task",
    "HOURS_PER_PERSON_PER_MONTH": "effort hours per person per month",
    "HOURLY_RATE": "loaded hourly cost of the staff involved",
}


def fmt(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def describe_input(i: ImpactInput) -> str:
    if i.label == "USER_ASSUMPTION":
        return f"{ROLE_NAMES[i.role]} = {fmt(i.value)} (user assumption)"
    support = "corroborated" if i.corroborated else "single source"
    return f"{ROLE_NAMES[i.role]} = {fmt(i.value)} ({i.label.lower()}, {support}; metric {i.metric_id})"


def describe_impact(impact: Impact) -> str:
    text = f"{fmt(impact.hours_per_month)} hours per month ({impact.formula})"
    if impact.cost_per_month is not None and impact.rate_input is not None:
        source = "user-supplied" if impact.rate_input.label == "USER_ASSUMPTION" else impact.rate_input.label.lower()
        text += f"; about {fmt(impact.cost_per_month)} per month in staff cost using a {source} hourly rate"
    if impact.single_source:
        text += ". Single-source estimate"
    return text


def describe_sizing(sizing: SizingResult, numbers: bool = True) -> str:
    if sizing.status == "SIZED" and sizing.impact:
        if numbers:
            return "Current-state effort: " + describe_impact(sizing.impact) + "."
        return ("Current-state effort was calculated from traceable inputs"
                + (" (single-source estimate)." if sizing.impact.single_source else "."))
    if sizing.status == "CONFLICTING_EVIDENCE":
        return "Sources disagree on a sizing input, so effort was not calculated."
    return BLOCK_SENTENCES.get(sizing.block, BLOCK_SENTENCES["MISSING_INPUTS"])


BLOCK_SENTENCES = {
    "MISSING_INPUTS": "Sizing inputs are missing, so effort was not calculated.",
    "UNRECONCILED_INPUTS": ("The documents give values for a sizing input that could not be reconciled "
                            "(they may describe different things), so effort was not calculated. "
                            "See the notes for the values to clarify."),
    "INCOMPATIBLE_INPUTS": ("The available sizing inputs do not describe the same items or period, "
                            "so effort was not calculated. See the notes for details."),
}


def missing_input_question(item: str) -> str:
    for role, name in ROLE_NAMES.items():
        item = item.replace(role, name)
    if item.endswith("?") or item.startswith("Confirm "):  # already phrased as a request
        return item[0].upper() + item[1:]
    item = re.sub(r"^(a|an|the)\s+", "", item, flags=re.IGNORECASE)
    return f"Can you provide the {item[0].lower() + item[1:]}?"
