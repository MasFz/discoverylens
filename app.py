"""DiscoveryLens Streamlit app: upload documents -> analyze -> review opportunities -> export.

Run with:  uv run streamlit run app.py

The UI is a thin layer over the existing pipeline. All analysis (verification,
comparison, sizing, quality gate, report) happens in `discoverylens`; this file
only collects inputs, runs the pipeline once per click, and displays the
RunResult. Wording helpers live in `discoverylens.presentation`.

Two modes:
- Live: a real AI model, OpenAI (default) or Anthropic, chosen in the sidebar.
  Requires that provider's API key. Never falls back to mocks or to the other provider.
- Demo: the synthetic sample documents with scripted (mocked) model responses.
"""

from __future__ import annotations

import os

import streamlit as st

from discoverylens import presentation as ui
from discoverylens.env import load_env_file
from discoverylens.ingest import load_documents
from discoverylens.llm import (
    API_KEY_VARS,
    DEFAULT_PROVIDER,
    PROVIDER_NAMES,
    PROVIDERS,
    LLMConfig,
    LLMError,
    create_llm,
    env_api_key,
)
from discoverylens.models import RunResult
from discoverylens.pipeline import run_pipeline
from discoverylens.report import render_report
from discoverylens_demo import DEMO_NOTICE, SAMPLE_NAME, demo_llm, sample_files

LIVE, DEMO = "Live analysis (real AI model)", "Demo (sample data, mocked AI responses)"
SIZING_BADGE_COLOR = {"SIZED": "green", "CONFLICTING_EVIDENCE": "red", "NEEDS_INFORMATION": "orange"}

st.set_page_config(page_title="DiscoveryLens", page_icon="🔎", layout="wide")
load_env_file()  # local .env; never overrides variables already set in the environment


# ---------------------------------------------------------------- session state

def init_state() -> None:
    defaults = {"phase": "idle", "result": None, "use_sample": False, "run_count": 0, "notice": None,
                "run_error": None}
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def request_run() -> None:
    # Runs as a widget callback, before the script re-executes, so the button is already
    # disabled in the run that performs the analysis (no double submission).
    if st.session_state.phase == "idle":
        st.session_state.phase = "requested"
        st.session_state.result = None
        st.session_state.run_error = None


def clear_result() -> None:
    st.session_state.result = None
    st.session_state.run_error = None


def default_provider() -> str:
    configured = os.environ.get("LLM_PROVIDER", "").strip().lower()
    return configured if configured in PROVIDERS else DEFAULT_PROVIDER


# ---------------------------------------------------------------- sidebar (settings, kept apart from the workflow)

def sidebar() -> tuple[str, LLMConfig | None, str | None, str | None]:
    """Returns (mode, live config, api key typed in the UI, configuration problem)."""
    with st.sidebar:
        st.header("Settings")
        busy = st.session_state.phase != "idle"
        default = 0 if env_api_key(default_provider()) else 1
        mode = st.radio("Analysis mode", [LIVE, DEMO], index=default, key="mode", on_change=clear_result,
                        disabled=busy)
        config, typed_key, problem = None, None, None
        if mode == LIVE:
            provider = st.radio("AI provider", PROVIDERS, index=PROVIDERS.index(default_provider()),
                                format_func=PROVIDER_NAMES.get, key="provider", on_change=clear_result,
                                disabled=busy, horizontal=True)
            name = PROVIDER_NAMES[provider]
            try:
                config = LLMConfig.from_env(provider)
            except LLMError as exc:
                problem = f"Invalid configuration: {exc.message}"
            if env_api_key(provider):
                st.success(f"{name} API key found in the environment.")
            else:
                typed_key = st.text_input(f"{name} API key", type="password", key=f"api_key_input_{provider}",
                                          help="Kept in memory for this browser session only. "
                                               "Never written to disk or logs.") or None
                if not typed_key:
                    problem = problem or (f"Live analysis needs an {name} API key "
                                          f"(set {API_KEY_VARS[provider][0]} or enter it above).")
            if config:
                model_var = "OPENAI_MODEL" if provider == "openai" else "DISCOVERYLENS_MODEL"
                st.markdown(f"Will use **{name}** · model `{config.model}`")
                st.caption(f"Set `{model_var}` to change the model. Cost estimate: "
                           f"{config.price_source or 'unknown (no pricing configured)'}.")
        else:
            st.info("Demo mode runs the real verification, sizing and reporting steps on the synthetic "
                    "sample, but every AI response is pre-written. No AI model is called.")
        st.divider()
        st.caption("All documents in this repository are synthetic. Uploaded files are treated as untrusted "
                   "data and are not stored.")
    return mode, config, typed_key, problem


# ---------------------------------------------------------------- inputs

def collect_files(mode: str) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Files selected for analysis, plus notes about skipped duplicates."""
    busy = st.session_state.phase != "idle"
    if mode == DEMO:
        st.markdown(f"**Sample documents:** {SAMPLE_NAME}. Demo mode only analyzes this sample; "
                    "switch to live analysis to upload your own documents.")
        return sample_files(), []

    uploads = st.file_uploader("Upload discovery documents", type=["txt", "md", "markdown", "xlsx"],
                               accept_multiple_files=True, disabled=busy,
                               help="Interview notes, procedures and spreadsheets (.txt, .md, .xlsx).")
    left, right = st.columns([1, 3])
    if not st.session_state.use_sample:
        left.button("Add sample documents", disabled=busy,
                    on_click=lambda: st.session_state.update(use_sample=True),
                    help=f"Adds the synthetic {SAMPLE_NAME} documents to this analysis.")
    else:
        left.button("Remove sample documents", disabled=busy,
                    on_click=lambda: st.session_state.update(use_sample=False))
        right.caption(f"The {SAMPLE_NAME} sample is included. Live mode sends it to the AI model.")

    files, notes, seen = [], [], set()
    candidates = [(f.name, f.getvalue()) for f in uploads or []]
    if st.session_state.use_sample:
        candidates += sample_files()
    for name, data in candidates:
        if name in seen:
            notes.append(f"{name}: selected more than once; only the first copy is used.")
            continue
        seen.add(name)
        files.append((name, data))
    return files, notes


def show_selection(documents, issues, notes) -> None:
    if not documents and not issues:
        st.caption("No documents selected yet.")
        return
    rows = [{"Document": d.filename,
             "Type": "Spreadsheet" if d.kind == "spreadsheet" else "Text",
             "Status": "Ready"} for d in documents]
    rows += [{"Document": i.filename, "Type": "—", "Status": "Cannot be used"} for i in issues]
    st.dataframe(rows, hide_index=True, width="stretch")
    for issue in issues:
        st.error(ui.load_issue_message(issue))
    for note in notes:
        st.warning(note)


# ---------------------------------------------------------------- analysis

def execute(mode: str, documents, issues, rate: float | None, config: LLMConfig | None,
            typed_key: str | None) -> None:
    st.session_state.phase = "running"
    st.session_state.run_count += 1
    if mode == DEMO:
        llm, pricing, run_mode = demo_llm(), None, "demo"
    else:
        try:
            llm = create_llm(config, api_key=typed_key)  # the selected provider only: no fallback
        except LLMError as exc:
            st.session_state.run_error = f"The AI service could not be configured: {exc.message}"
            st.session_state.phase = "idle"
            return
        pricing, run_mode = config, "live"

    with st.status("Analyzing discovery materials…", expanded=True) as box:
        box.write(f"✓ {ui.STAGE_LABELS['read']}: {len(documents)} document(s) loaded.")
        current: dict[str, str | None] = {"stage": None}

        def progress(stage: str, detail: str | None) -> None:
            label = ui.STAGE_LABELS.get(stage, stage)
            if stage != current["stage"]:
                current["stage"] = stage
                box.write(f"{label}…")
            box.update(label=f"{label}" + (f" — document {detail}" if detail else "") + "…")

        try:
            result = run_pipeline(documents, llm, load_issues=issues, user_hourly_rate=rate, pricing=pricing,
                                  mode=run_mode, progress=progress)
        except Exception as exc:  # an unexpected defect; never replaced by mocked output
            box.update(label="The analysis stopped because of an unexpected error.", state="error")
            st.session_state.run_error = f"Unexpected error ({type(exc).__name__}). No results were produced."
            st.session_state.phase = "idle"
            return
        state = "error" if result.status == "FAILED" else "complete"
        box.update(label=f"{ui.RUN_STATUS_TEXT[result.status]}.", state=state, expanded=False)
    st.session_state.result = result
    st.session_state.phase = "idle"
    st.rerun()


# ---------------------------------------------------------------- results

def show_status(result: RunResult) -> None:
    text = f"**{ui.RUN_STATUS_TEXT[result.status]}.**"
    reasons = "".join(f"\n- {r}" for r in result.status_reasons)
    {"COMPLETE": st.success, "PARTIAL": st.warning, "FAILED": st.error}[result.status](text + reasons)
    st.caption(ui.EXECUTION_NOTE)


def show_overview(result: RunResult) -> None:
    o = ui.overview(result)
    cols = st.columns(4)
    cols[0].metric("Documents processed", f"{o.documents_processed} of {o.documents_submitted}")
    cols[1].metric("Opportunities identified", o.opportunities)
    cols[2].metric("With quantified impact", o.quantified)
    cols[3].metric("Conflicting or insufficient evidence", o.conflicting_or_insufficient)


def show_opportunity(opp, result: RunResult) -> None:
    filenames = {d.id: d.filename for d in result.documents}
    docs = {d.id: d for d in result.documents}
    with st.container(border=True):
        st.subheader(opp.title)
        st.markdown(f":{SIZING_BADGE_COLOR[opp.sizing.status]}-badge[{ui.SIZING_LABELS[opp.sizing.status]}] "
                    f":gray-badge[{ui.support_label(opp)}]")
        st.write(opp.summary)

        left, right = st.columns(2)
        with left:
            st.markdown("**Current-state impact**")
            st.write(ui.impact_text(opp))
            for line in ui.impact_inputs(opp):
                st.caption(line)
            for note in opp.sizing.notes:
                st.caption(ui.humanize(note))
            conflicts = ui.contradictions(opp, filenames)
            if conflicts:
                st.markdown("**Conflicting information**")
                for line in conflicts:
                    st.warning(line)
            if opp.missing_information:
                st.markdown("**Missing information**")
                st.markdown("\n".join(f"- {ui.humanize(m)}" for m in opp.missing_information))
            if opp.follow_up_questions:
                st.markdown("**Follow-up questions**")
                st.markdown("\n".join(f"- {q}" for q in opp.follow_up_questions))
        with right:
            rec = opp.recommendation
            st.markdown("**Recommended initiative** _(a hypothesis to review, not a finding)_")
            if rec is None:
                st.write("No recommendation was produced.")
            else:
                st.markdown(f":blue-badge[{ui.CATEGORY_LABELS[rec.category]}]")
                st.markdown(f"**{rec.initiative}**")
                st.write(rec.rationale)
                if rec.evidence_ids:
                    st.caption("Based on evidence " + ", ".join(rec.evidence_ids))
                if rec.limitations:
                    st.markdown("Limitations:\n" + "\n".join(f"- {x}" for x in rec.limitations))
                if rec.source == "GATE_FALLBACK":
                    st.caption("Conservative default: the AI-proposed recommendation was missing or did not "
                               "pass the quality checks.")
                elif result.mode == "demo":
                    st.caption("Pre-written demo response (no AI model was called), checked by the quality rules.")
                else:
                    st.caption("Proposed by the AI model and checked by deterministic quality rules.")

        items = ui.evidence_items(opp, result)
        with st.expander(f"Supporting evidence ({len(items)})"):
            st.caption("Each source reference was checked to exist in the document. Whether each summary "
                       "faithfully represents its source was not automatically verified.")
            for e, label, source in items:
                st.markdown(f"**{e.id}** · {label} — {e.claim}")
                if e.reference.kind == "text":
                    loc = e.reference.location
                    lines = f"line {loc.line_start}" if loc.line_start == loc.line_end else \
                        f"lines {loc.line_start}–{loc.line_end}"
                    sheet = docs[e.document_id].kind == "spreadsheet"
                    st.caption(f"{filenames[e.document_id]}, {lines}"
                               + (" of the text extracted from the workbook" if sheet else ""))
                    st.markdown("> " + e.reference.quote.replace("\n", "\n> "))
                else:
                    st.caption(f"{filenames[e.document_id]} — computed from spreadsheet records "
                               f"(fact {e.reference.fact_id})")
                    st.markdown(f"> {e.reference.description} = {e.reference.value}")


def show_exports(result: RunResult) -> None:
    st.markdown("#### Export")
    stem = f"discoverylens_{result.mode}_{result.run_id}"
    left, right, _ = st.columns([1, 1, 2])
    left.download_button("Download report (Markdown)", render_report(result), file_name=f"{stem}.md",
                         mime="text/markdown", on_click="ignore")
    right.download_button("Download data (JSON)", result.model_dump_json(indent=2), file_name=f"{stem}.json",
                          mime="application/json", on_click="ignore",
                          help="Full structured result for technical inspection.")


def show_diagnostics(result: RunResult) -> None:
    d = result.diagnostics
    u = ui.usage(result)
    with st.expander("Technical diagnostics"):
        runtime = "unknown" if result.duration_ms is None else f"{result.duration_ms / 1000:.2f}s"
        provider = PROVIDER_NAMES.get(result.provider or "", "not applicable")
        st.markdown(f"- Execution mode: **{result.mode}**\n- Provider: {provider}\n- Model: `{result.model}`\n"
                    f"- Total runtime: {runtime}")
        if result.mode == "demo":
            st.markdown(f"- Model calls: none ({u.scripted_responses} scripted responses). Tokens, model "
                        "latency, retries and cost are **not applicable**, not zero.")
        else:
            st.markdown(f"- Model calls: {u.model_calls} ({u.failed_calls} failed), retries: {u.retries}\n"
                        f"- Tokens: {u.input_tokens:,} input, {u.output_tokens:,} output "
                        f"({u.reasoning_tokens_text} reasoning, included in output; "
                        f"{u.cached_input_tokens_text} cached input)\n"
                        f"- Estimated API cost: {u.cost}")
            if u.latency_by_stage_s:
                st.markdown("- Model latency by stage: " +
                            ", ".join(f"{k} {v:.1f}s" for k, v in u.latency_by_stage_s.items()))
        if d.stage_timings:
            st.markdown("**Stage durations**")
            st.dataframe([{"Stage": t.stage, "Seconds": round(t.duration_ms / 1000, 3)} for t in d.stage_timings],
                         hide_index=True)
        if d.document_statuses:
            st.markdown("**Documents**")
            st.dataframe([{"Document": s.filename, "Status": s.status, "Claims proposed": s.claims_proposed,
                           "Verified": s.claims_verified, "Rejected": s.claims_rejected, "Error": s.error or ""}
                          for s in d.document_statuses], hide_index=True)
        filenames = {doc.id: doc.filename for doc in result.documents}
        sections = [
            ("Instruction-like text found in documents (never followed)",
             [f"{filenames.get(f.document_id, f.document_id)}, line {f.line} ({f.pattern}): {f.excerpt}"
              for f in d.security_flags]),
            ("Quarantined evidence (excluded from the analysis)", [f"{e.id}: {e.claim}" for e in d.quarantined_evidence]),
            ("Rejected evidence (failed source verification)",
             [f"{filenames.get(r.document_id, r.document_id)} — {r.reason}: {r.claim[:160]}" for r in d.rejected_claims]),
            ("Invalid references from the model (ignored)", [f"{r.stage}: {r.reference} — {r.detail}"
                                                              for r in d.invalid_references]),
            ("Quality-gate interventions", [f"{g.opportunity_id or '-'} {g.rule}: {g.detail} → {g.action}"
                                            for g in d.gate_issues]),
            ("Files not loaded", [ui.load_issue_message(i) for i in d.load_issues]),
        ]
        for title, lines in sections:
            st.markdown(f"**{title}:** " + ("none" if not lines else ""))
            if lines:
                st.markdown("\n".join(f"- {x}" for x in lines))
        st.caption("Quality checks verify references, figures and arithmetic. They are not a full "
                   "hallucination detector. Prompts and document contents are not logged.")


def show_results(result: RunResult) -> None:
    st.divider()
    st.header("Results")
    if result.mode == "demo":
        st.warning(f"**{DEMO_NOTICE}**")
    show_status(result)
    show_overview(result)
    if result.hourly_rate_assumption is not None:
        st.caption(f"Staff cost uses your assumed loaded hourly rate of ${result.hourly_rate_assumption:,.2f}.")
    if not result.opportunities:
        st.info("No opportunities are shown because the analysis failed." if result.status == "FAILED"
                else "No opportunities were identified in these documents.")
    for opp in result.opportunities:
        show_opportunity(opp, result)
    show_exports(result)
    show_diagnostics(result)
    st.button("Start a new analysis", on_click=clear_result)


# ---------------------------------------------------------------- page

def main() -> None:
    init_state()
    if st.session_state.phase == "running":
        # The previous script run was interrupted mid-analysis (e.g. the page was changed during it).
        # Do not re-run automatically: that could repeat paid model calls.
        st.session_state.phase = "idle"
        st.session_state.notice = "The previous analysis was interrupted before it finished. Run it again if needed."

    mode, config, typed_key, problem = sidebar()
    st.title("DiscoveryLens")
    st.markdown("Turn interview notes, procedures and spreadsheets into evidence-backed consulting "
                "opportunities. Every finding links to its source; calculations are done by code; "
                "conflicting and missing information is shown, not hidden.")
    if mode == DEMO:
        st.warning(f"**{DEMO_NOTICE}**")
    if st.session_state.notice:
        st.info(st.session_state.notice)
        st.session_state.notice = None

    st.markdown("#### 1. Select documents")
    files, notes = collect_files(mode)
    documents, issues = load_documents(files)
    show_selection(documents, issues, notes)

    st.markdown("#### 2. Assumptions (optional)")
    rate = st.number_input("Loaded hourly labor cost (USD)", min_value=0.01, value=None, step=1.0,
                           placeholder="Leave empty to use only rates found in the documents",
                           disabled=st.session_state.phase != "idle",
                           help="Your assumption. When provided it is used for cost estimates instead of any "
                                "rate in the documents, and is labeled as a user assumption.")

    st.markdown("#### 3. Analyze")
    blocked = problem if mode == LIVE else None
    if blocked:
        st.info(f"{blocked} Add it under **Settings** in the sidebar, or switch to demo mode.")
    st.button("Analyze discovery materials", type="primary", on_click=request_run,
              disabled=bool(blocked) or not documents or st.session_state.phase != "idle")

    if st.session_state.phase == "requested":
        execute(mode, documents, issues, rate, config, typed_key)
    if st.session_state.run_error:
        st.error(st.session_state.run_error)
    if st.session_state.result is not None:
        show_results(st.session_state.result)


main()
