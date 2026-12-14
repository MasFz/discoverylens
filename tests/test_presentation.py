"""Business-facing wording helpers and the demo package boundary."""

from __future__ import annotations

from discoverylens import presentation as ui
from discoverylens.ingest import load_documents
from discoverylens.pipeline import run_pipeline
from discoverylens_demo import DEMO_NOTICE, SAMPLE_DIR, demo_llm, sample_files
from tests.conftest import REPO_ROOT


def demo_result(**kwargs):
    documents, issues = load_documents(sample_files())
    return run_pipeline(documents, demo_llm(), load_issues=issues, mode="demo", **kwargs)


def test_invalid_files_produce_readable_messages():
    _, issues = load_documents([("notes.pdf", b"%PDF"), ("empty.txt", b""), ("bad.xlsx", b"not a workbook"),
                                ("latin.txt", "caf\xe9".encode("latin-1"))])
    messages = [ui.load_issue_message(i) for i in issues]
    assert messages[0] == "notes.pdf: this file type is not supported. Use .txt, .md or .xlsx files."
    assert messages[1] == "empty.txt: the file is empty, so there is nothing to analyze."
    assert messages[2].startswith("bad.xlsx: the file could not be read")
    assert messages[3].startswith("latin.txt: the file could not be read")


def test_unquantified_impact_is_never_rendered_as_a_number():
    result = demo_result()
    for o in result.opportunities:
        text = ui.impact_text(o)
        if o.sizing.impact is None:
            assert text.startswith("Not quantified") and not any(ch.isdigit() for ch in text)
            assert ui.impact_inputs(o) == []
        else:
            assert "staff hours per month" in text


def test_cost_is_described_as_not_calculated_without_a_rate_and_labeled_with_one():
    without = {o.title: o for o in demo_result().opportunities}
    single = next(o for o in without.values() if o.sizing.impact and o.sizing.impact.cost_per_month is None)
    assert "cost not calculated" in ui.impact_text(single)
    with_rate = next(o for o in demo_result(user_hourly_rate=50).opportunities if o.title == single.title)
    assert "user assumption" in " ".join(ui.impact_inputs(with_rate))


def test_contradictions_show_both_values_and_sources():
    result = demo_result()
    filenames = {d.id: d.filename for d in result.documents}
    conflicted = [o for o in result.opportunities if o.sizing.status == "CONFLICTING_EVIDENCE"]
    assert conflicted
    lines = ui.contradictions(conflicted[0], filenames)
    assert lines and lines[0].startswith("Sources disagree:")
    metrics = conflicted[0].sizing.conflicting_comparisons[0]
    values = {m.id: m for m in conflicted[0].metrics}
    for mid in (metrics.metric_a, metrics.metric_b):
        assert filenames[values[mid].document_id] in lines[0]


def test_overview_counts_follow_the_result():
    o = ui.overview(demo_result())
    assert (o.documents_submitted, o.documents_processed, o.opportunities) == (8, 8, 4)
    assert o.quantified + o.conflicting_or_insufficient == o.opportunities


def test_usage_distinguishes_not_applicable_from_zero():
    u = ui.usage(demo_result())
    assert u.model_calls is None and u.input_tokens is None and u.output_tokens is None
    assert "Not applicable" in u.cost


def test_humanize_replaces_role_codes():
    assert ui.humanize("Agreed value for MONTHLY_VOLUME") == "Agreed value for monthly volume of items handled"


def test_progress_hook_reports_real_stages_in_order():
    events = []
    demo_result(progress=lambda stage, detail: events.append((stage, detail)))
    stages = [s for s, d in events if d is None]
    assert stages == ["security_scan", "extract", "verify", "consolidate", "compare_and_size", "recommend", "gate"]
    assert [d for s, d in events if d][0] == "1 of 8: finance_receipts_q3_2026.xlsx"
    assert set(stages) <= set(ui.STAGE_LABELS)


def test_demo_package_reads_only_sample_documents_not_ground_truth():
    assert SAMPLE_DIR.name == "documents" and SAMPLE_DIR.is_dir()
    source = "\n".join(p.read_text() for p in (REPO_ROOT / "discoverylens_demo").glob("*.py"))
    assert "ground_truth" not in source and "yaml" not in source.lower()
    assert "lumen" not in source.lower()
    assert "No live AI analysis has been performed" in DEMO_NOTICE
