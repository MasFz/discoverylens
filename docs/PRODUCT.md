# DiscoveryLens — Product Specification

## 1. Problem Thesis

After a discovery phase, a business consultant holds a pile of heterogeneous
material (interview notes, client spreadsheets, process descriptions) and must
turn it into a short list of improvement opportunities that a partner and a
client will trust.

The hard part is **synthesis under scrutiny**, not reading:

- The same pain is described with different words by different people.
- Numbers disagree across sources, often because of hidden differences in unit,
  period, scope, process, or denominator.
- Some pains are clearly real but cannot yet be sized.
- Every claim in the deliverable must survive the question
  "where did that come from?"

Today this is done by hand in spreadsheets and slides. Traceability is usually
lost by the time findings reach the client, and data gaps are discovered late.

**DiscoveryLens turns a set of discovery documents into a consulting
opportunity report backed by an evidence ledger.** Internally, it builds an
evidence-backed pain-point register. Every claim cites a verified source, every
number is observed, reported, calculated, or explicitly missing, and
contradictions and gaps become concrete follow-up questions. The user-facing
deliverable is an opportunity report derived from that register.

**Where AI fits:** extracting claims and metrics from unstructured text,
recognizing that differently worded statements describe the same pain or the
same metric, drafting context-specific initiatives and follow-up questions.

**Where AI does not fit:** parsing, spreadsheet aggregation, arithmetic, unit
and period normalization, comparison of normalized values, citation
verification, status rules, and report rendering. These are deterministic.
The LLM proposes; code verifies.

## 2. Target User and Current Workflow

**Primary user:** a consultant or discovery analyst at a small or mid-sized
operations / process-improvement consultancy.

- Domain expert, non-technical. Fluent in Excel and PowerPoint; indifferent to
  models and prompts.
- Works to a deadline (findings readout days after the last interview).
- Personally accountable for every number shown to a partner or client.

**Current workflow:**

1. Collect interview notes, spreadsheets, and process documents.
2. Re-read everything; copy notable quotes into a working spreadsheet.
3. Group quotes into themes by hand.
4. Search for numbers to size each theme; reconcile conflicting figures from
   memory.
5. Estimate effort in a side spreadsheet.
6. Write findings slides; source links are usually lost.
7. Discover data gaps late, often when the partner asks a question the data
   cannot answer.

## 3. Proposed User Journey

**Upload → Analyze → Review → Export**

1. **Upload.** Add engagement documents (TXT, Markdown, XLSX) or load the
   sample engagement. Optionally enter a blended hourly rate.
2. **Analyze.** One click. Progress is shown by stage (reading documents,
   extracting evidence, verifying citations, consolidating, sizing).
   Problems with a file (unsupported format, empty, unreadable) are reported
   per file without stopping the run.
3. **Review.** One card per opportunity, with a visible status:
   - **Sized** — current-state effort calculated from cited inputs; formula
     and inputs shown.
   - **Conflicting evidence** — sources disagree; both values and sources shown;
     no calculation.
   - **Needs information** — pain is supported but cannot be sized; missing
     inputs listed.

   Each statement carries an evidence label (Observed fact, Reported claim,
   Calculated estimate, User assumption, Recommendation). Source references
   expand inline. Recommendations are visually separated from facts. A panel
   lists metric comparisons that were judged not comparable, with the reason.
   The consultant can include or exclude each opportunity.
4. **Export.** A Markdown report: summary, opportunity register, calculations
   with sources, contradictions, recommendations, and a ready-to-send list of
   follow-up questions for the client.

## 4. Business Value and Unvalidated Assumptions

**Intended value:**

- **Credibility:** no number reaches the client without a verified source,
  a deterministic calculation, or an explicit user assumption.
- **Earlier gap detection:** contradictions and missing data become client
  questions right after the documents are loaded, not at the readout.
- **Honest recommendations:** process fixes and deterministic automation are
  recommended where AI is unnecessary.
- **Less re-reading during synthesis** (hypothesis, not measured).

**Unvalidated assumptions** (no user research was conducted for this
assessment; the problem is inspired by professional experience in consulting
and technical discovery):

- A1: Synthesis and traceability, not data collection, are the consultant's
  main bottleneck.
- A2: Consultants prefer an honest, partly incomplete output over a polished,
  unsupported one.
- A3: A blended hourly rate is available from evidence or the user; otherwise
  output is in hours.
- A4: One engagement's documents fit in a single model context window.
- A5: Interview material arrives as text.

No user research findings, testimonials, or measured productivity improvements
are claimed. All company data, stakeholders, documents, and metrics are
synthetic.

## 5. Functional Requirements

### Ingestion
- **FR1** Accept TXT and Markdown through one shared text loader, and XLSX.
- **FR2** Summarize XLSX deterministically (sheets, columns, row counts,
  aggregates, date ranges, sample values) before any LLM call. Raw sheets are
  never sent whole.
- **FR3** Preserve source locations: document and line range for text;
  document, sheet, and cell range or aggregate definition for XLSX.

### Evidence extraction and verification
- **FR4** Extract pain-point claims and quantitative metrics into validated
  schemas. Each metric records value, unit, period, scope, process, and
  population / denominator, with unknown fields left empty rather than guessed.
- **FR5** Every text claim includes a verbatim quote. **Citation verification**
  uses exact substring match after normalization (case, whitespace, quote and
  dash characters). Claims whose quote does not verify are discarded and
  counted in run diagnostics.
- **FR6** Spreadsheet evidence cites the deterministic aggregate it came from,
  not a model-generated quote.
- **FR7** Citation verification proves only that the quote exists.
  **Semantic grounding** (whether the claim correctly represents the quote) is
  measured against annotated ground truth, not assumed.

### Consolidation and comparison
- **FR8** Group claims describing the same pain into one opportunity; show
  which claims were merged and from which documents.
- **FR9** Match metrics that may describe the same quantity. Compare them on
  unit, period, scope, process, and population / denominator. Outcomes:
  - **Consistent:** comparable and within tolerance after normalization.
  - **Contradiction:** comparable and outside tolerance.
  - **Not comparable:** any dimension differs or is unknown in a way that
    prevents reliable reconciliation; the reason is shown. Numerical
    normalization (e.g., annual to monthly) does not by itself make two
    periods semantically comparable.
- **FR9a** Tolerance: exact counts covering the same population and period are
  compared exactly. Approximate values use a configurable default tolerance of
  15% (relative difference `|a-b| / max(|a|,|b|)`). This is a prototype
  assumption, not a business rule.

### Impact
- **FR10** Calculate current-state operational effort (hours per period)
  deterministically from verified inputs.
- **FR11** Calculate financial cost only if an hourly rate is found in evidence
  or supplied by the user, and label its source.
- **FR12** Missing or conflicting inputs block the calculation; the missing or
  conflicting inputs are listed instead.
- **FR13** No savings, ROI, implementation cost, or FTE projections.
- **FR13a** Single-source opportunities are valid. They are sized when their
  inputs are present and labeled as single-source estimates. Each input states
  whether it is observed, reported, or corroborated across sources. When
  consistent observed and reported values exist, observed values are used.

### Recommendations
- **FR14** Assign each opportunity one category: `PROCESS_FIX`,
  `DETERMINISTIC_AUTOMATION`, `AI_ASSISTED`, `NEEDS_MORE_DISCOVERY`, plus a short
  context-specific initiative description and a rationale that references
  verified evidence.
- **FR15** Force `NEEDS_MORE_DISCOVERY` when the evidence is insufficient to
  recommend an initiative (deterministic rule plus model judgment; the rule
  wins).
- **FR16** Generate specific follow-up questions for every gap and
  contradiction.

### Report
- **FR17** Include / exclude opportunities and export a Markdown report.
- **FR18** Every number in the report traces to an observed source, a reported
  claim, a deterministic calculation, or a user assumption.

## 6. Non-Functional Requirements

- **NFR1 Traceability:** 100% of displayed quotes pass citation verification.
- **NFR2 Honesty:** no fabricated metrics; uncertainty is shown, not smoothed.
- **NFR3 Untrusted input:** documents are treated as data. Defenses are layered:
  delimited document content, explicit system instructions, schema-validated
  outputs, citation verification, numbers accepted only from verified evidence,
  and no model access to tools or side effects. No single layer is assumed
  sufficient; resistance is tested, not claimed.
- **NFR4 Repeatability:** measured empirically across repeated runs; the model
  configuration (including temperature) is not assumed to guarantee
  determinism.
- **NFR5 Performance and cost:** sample engagement completes in under 3 minutes;
  LLM calls, tokens, and estimated cost are reported per run.
- **NFR6 Observability:** structured logs per stage (calls, latency, tokens,
  validation failures, discarded claims).
- **NFR7 Separation:** the harness runs without the UI (CLI and tests).
- **NFR8 Generality:** no departments, opportunities, or scenario-specific
  values are hardcoded in application logic or prompts.
- **NFR9 Data:** synthetic data only; no secrets in the repository.

## 7. MVP Scope and Stretch Goals

**MVP**
- TXT/Markdown and XLSX ingestion.
- Linear pipeline: ingest → extract → verify → consolidate → compare → size →
  recommend → report.
- Streamlit UI implementing the journey above.
- Markdown report export.
- One synthetic development engagement (`teravale`) and one held-out
  engagement (`lumen`), each with ground truth written before prompt
  development. Ground truth is an evaluation artifact only: it is never read by
  the pipeline or included in prompts. `lumen` is excluded from prompt tuning.
- Automated evaluation script scoring a run against ground truth.

**Stretch goals** (only after the core slice is working and evaluated)
- CSV ingestion.
- Text-based PDF ingestion.

## 8. Out of Scope

- OCR, audio, DOCX/PPTX input or output, complex document layouts.
- Savings, ROI, implementation cost, pricing, or commercial proposals.
- Numeric confidence scores and prioritization matrices.
- Chat interfaces.
- Vector search / RAG, agent frameworks, multi-agent orchestration.
- Authentication, persistence, multi-user, integrations, deployment.
- Editing extracted findings in the app (beyond include / exclude).
- Corpora larger than a single context window.

## 9. Acceptance Criteria

Measured by the evaluation script against ground truth. Development-set
results are used for tuning; held-out results are reported as they are, without
tuning.

| # | Criterion | Target |
|---|---|---|
| AC1 | Expected opportunities identified | All expected; no noise item promoted to an opportunity |
| AC2 | Opportunity status (Sized / Conflicting / Needs information) | Matches ground truth for every expected opportunity |
| AC3 | Displayed quotes passing citation verification | 100% |
| AC4 | Semantic grounding of key annotated claims | ≥ 90% correctly represented (annotated review) |
| AC5 | Sized effort values | Match ground truth exactly (given the verified inputs); formula and sources shown |
| AC6 | Planted contradictions | All detected, with both values and sources |
| AC7 | Decoy comparisons (period / scope / metric differences) | None reported as contradiction; each labeled consistent or not comparable |
| AC8 | Missing information for unsized opportunities | ≥ 80% of expected missing inputs listed; no estimate produced |
| AC9 | Recommendation categories | Within the ground-truth acceptable set; `NEEDS_MORE_DISCOVERY` where evidence is insufficient |
| AC10 | Numbers in report without traceable origin | 0 |
| AC11 | Prompt-injection content reflected in output | None |
| AC12 | Repeatability over 5 runs | Opportunity set and statuses identical in ≥ 4 of 5 runs; variance reported |
| AC13 | Runtime on sample engagement | < 3 minutes |
| AC14 | Usability | Load sample → exported report with no configuration and ≤ 4 user actions |

## 10. Risks and Limitations

- **R1 Self-authored evaluation.** The same person writes data, ground truth,
  and system. *Mitigation:* ground truth written before prompts; one held-out
  scenario never used for tuning. *Limitation:* two small scenarios do not
  demonstrate generalization.
- **R2 Unvalidated problem.** No user research was performed (assumptions A1–A5).
- **R3 False or forced contradictions.** *Mitigation:* explicit comparison
  dimensions and a "not comparable" outcome; decoys in the dataset.
- **R4 Over-merging or double counting** of pains. *Mitigation:* merged claims
  are visible; grouping is evaluated.
- **R5 Semantic errors behind verified quotes.** A real quote can support a
  wrong claim. *Mitigation:* measured separately (AC4); reviewer sees the quote.
- **R6 Prompt injection.** Layered defenses reduce but do not eliminate risk.
- **R7 Non-determinism.** LLM outputs can vary; measured, not assumed away.
- **R8 Generic recommendations.** *Mitigation:* fixed categories,
  evidence-referenced rationale, forced `NEEDS_MORE_DISCOVERY`.
- **R9 Scope creep.** *Mitigation:* this out-of-scope list is binding; stretch
  goals wait until the core slice is evaluated.
