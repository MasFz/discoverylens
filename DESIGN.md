# DiscoveryLens: Design

## Problem Thesis

**Who.** A consultant or discovery analyst at a small or mid-sized operations
consultancy, in the days between the last discovery interview and the findings
readout. They know the domain and live in Excel and PowerPoint. They do not care
which model runs underneath. They are personally accountable for every number a
partner or client sees.

**The pain.** Reading the material is not the hard part. Synthesis under scrutiny
is:
- The same pain is described in different words by different people.
- Figures disagree across sources, often because of a hidden difference in period,
  scope, population or unit.
- Some pains are clearly real but cannot be sized yet.
- Every claim must survive the question "where did that come from?"

Today this happens in side spreadsheets. Source links are lost, conflicts are
missed, and data gaps surface when a partner asks a question the data cannot
answer. The cost is days of senior time per engagement, plus a worse failure:
confidently presenting a wrong number to a client.

**Why an AI harness fits, and where it does not.** Reading unstructured notes,
recognizing that two statements describe the same pain or the same quantity, and
drafting next steps are semantic tasks, and LLMs are good at them. Citation
checking, arithmetic, comparisons and the decision to put a number on something
are not semantic tasks. They need to be deterministic and auditable. A plain
chatbot fails exactly where the consultant is most exposed.

This framing comes from my own consulting experience. It was not validated with
user interviews, and all scenarios are synthetic.

## End User & Interface

The interface is a single Streamlit page. The journey is: **select documents →
(optional) hourly-cost assumption → Analyze → review → export**.

A web page fits a consultant who works with files: they drop in what they
collected and download something to put into a deck. A chat interface would ask
them to know what to ask. The decisions that matter for this user:

- **One button, real progress.** The progress messages correspond to real pipeline
  stages. The button disables during a run, so a paid analysis is never repeated by
  accident.
- **A status on every opportunity, in plain words.** Sized, Conflicting evidence or
  Needs information. When a figure is shown, its formula and inputs are shown, and
  an interview estimate is labeled as such.
- **Facts before opinions.** Each statement is labeled observed (computed from a
  spreadsheet), reported (said or written by someone), calculated (by code) or user
  assumption. Recommendations are visually separate and marked as hypotheses.
- **Abstention is a result.** When the tool cannot size something, it says why and
  turns the gap into follow-up questions for the client. A wrong number costs this
  user more than a missing one.
- **Honest failure.** If documents fail or the API errors, the run is marked
  PARTIAL or FAILED with the reason, and nothing falls back silently. Demo mode,
  with hand-written model responses, is labeled on every screen and export.
- **Diagnostics out of the way.** Tokens, cost, rejected claims and security flags
  sit in a collapsed section.

The weakest part of the experience today: when sizing is blocked, the explanation
is accurate but technical. It lists metric IDs and raw labels such as "rows".

## Architecture & Harness

A linear Python pipeline, with no agent loop:

```
ingest → profile → security scan → extract (LLM, per document) → verify → quarantine
       → consolidate (LLM) → compare → size → recommend (LLM) → quality gate → report
```

**The model proposes, code decides.** Three kinds of LLM call do semantic work:
- one extraction call per document;
- one consolidation call that groups evidence, restates each metric's context and
  proposes which metric plays which sizing role;
- one recommendation call.

Everything else is deterministic:
- **Evidence traceability.** Every claim must cite an exact quote or a fact
  computed by the spreadsheet profiler. Code verifies the quote exists (after
  normalization) and that a metric's value appears in it, or equals the computed
  fact. Code also assigns provenance: observed or reported. Claims that fail are
  rejected and listed.
- **Structured outputs.** Strict JSON schemas are generated from Pydantic models
  and validated again in code. The model never assigns IDs, never changes a value
  and never computes a figure. Unknown references are dropped and counted.
- **Contradiction handling.** Every pair of metrics in an opportunity is compared
  in code. A contradiction is declared only when all context dimensions are known
  and equal: measure, unit, period, scope, process and population. Anything else
  is "not comparable". A spreadsheet column's mean and maximum are not competing
  estimates.
- **Abstention in sizing.** Sizing is volume × minutes per item, or people × hours.
  It runs only if three checks pass:
  1. each input is a typical value, not a minimum, maximum or stated bound;
  2. no other verified metric in the opportunity could fill the same role without
     being reconcilable;
  3. the inputs describe the same period and population.

  Otherwise the status says why. Code never swaps a proposed input for another;
  it only refuses to choose.
- **Quality gate.** Recommendation evidence must belong to the opportunity. Every
  figure in titles, summaries and recommendations must trace to verified evidence
  or to a computed impact, otherwise it is withheld. Impacts are recomputed.
  Fallbacks are labeled.
- **Untrusted input.** Documents are wrapped as data. Instruction-like text is
  flagged, and evidence quoting it is quarantined. Figures enter the report only
  through verification, and the model has no tools.
- **Observability.** Each call records tokens, latency, attempts, the served model
  version and estimated cost. One retry loop handles transient errors only. Every
  sizing acceptance, rejection and block is written into the result.

## Tooling & Trade-offs

| Choice | Why |
|---|---|
| Python, uv | Fast, reproducible setup: a lockfile and one command. |
| Pydantic v2 | One definition gives both the model's output schema and its validation, and it separates "proposed by the model" from "verified by code" types. |
| Streamlit | A real file-upload, review and export interface in one file. It fits a single-user prototype. |
| OpenPyXL | Reads workbooks from bytes so the profiler can compute facts. |
| Official Anthropic and OpenAI SDKs | Built for Anthropic. The requested Anthropic key never arrived, so a ~70-line OpenAI adapter was added behind the same interface. All real evaluations ran on OpenAI `gpt-5.4-mini`. The Anthropic path has offline tests only. |
| pytest | 266 offline tests with mocked models, including regression tests built from real run outputs. |

**What I deliberately did not use:**
- **LangGraph or multi-agent orchestration.** The workflow is a fixed sequence, and
  a graph or agents would add non-determinism and debugging cost for no gain.
- **RAG or a vector store.** A discovery pack fits in context, and per-document
  extraction with exact citations is more auditable than retrieval.
- **MCP or tool calling.** The model needs no side effects, and giving it none is
  part of the injection defense.
- **External infrastructure** (databases, queues, deployment). Not needed for the
  slice.

## Reflections & Evaluation

### Time Invested

Approximately 18 hours of active work, spread across several days alongside my professional commitments.

This includes problem framing, architectural design, AI-assisted development, evaluation, regression analysis, documentation, technical review, and preparation of the demo video.

AI coding assistants were used extensively throughout the project, as encouraged by the challenge.

**How quality is measured.** Two synthetic companies with hand-written ground
truth:
- Teravale, used for development;
- Lumen, held out and run once on frozen code.

An evaluator scores opportunity matching, sizing status, figures, contradictions,
recommendations, injection and noise. Four live runs are published in
`docs/results/`.

**What the runs taught me, including the bad parts.**
- **Baseline 1** was safe but incomplete:
  - it missed one opportunity;
  - it reported three false contradictions (a column's mean vs its min and max);
  - it sized nothing.
- **Baseline 2** fixed coverage and the false contradictions, but produced **two
  wrong figures**:
  - 383 h and $18,400 from a total volume times a subgroup's "20 minutes or more";
  - 195 h from a reported count, while a differently labeled observed count was
    ignored.

  Its earlier safety had partly been luck: the checks validated each number, not
  whether the numbers belonged together.
- **Baseline 3** added the three sizing checks. With them, no misleading figure was
  produced, and the regression tests reproduce the baseline-2 failures.
- **Held-out Lumen** confirmed the same profile:
  - no wrong figure;
  - injection and noise were handled;
  - 3 of 3 opportunities were found with correct recommendation categories.

  But the expected 128 h impact was blocked, because subgroup counts from the same
  log were treated as rivals. The real 700 vs 294 contradiction was not flagged:
  the model labeled the two figures differently, and my "at least" keyword check
  misread "at least one line" as a bound.

Across the frozen runs, the tool produced 1 of 3 expected impacts and flagged 0 of
2 real contradictions as contradictions. It is reliable in what it asserts but
conservative, and it misses things.

**Four different kinds of checking:**
1. **Structural validation:** the output has the right shape (schemas, Pydantic).
2. **Citation verification:** the quote or fact exists in the source.
3. **Semantic grounding:** the claim faithfully represents the source. This is
   *not* automated; the evaluator produces a manual-review list.
4. **Business-rule validation:** these numbers may be compared or multiplied at
   all.

Baseline 2 passed the first two and failed the fourth.

**Remaining limitations.** The harness does not guarantee the absence of
hallucinations or incorrect numbers.
- **Label dependence.** Comparability depends on the LLM's semantic labels, so
  real contradictions can surface only as "values to reconcile".
- **Over-conservative blocks.** These come from subgroup counts and unparseable
  periods such as "Q3" with no year.
- **Unknown context passes some checks.** Missing context is not treated as
  incompatible, because interview estimates rarely state a period. So unknown
  context can still pass some checks.
- **English-only heuristics.** Bound and subgroup detection uses English keywords,
  and it is fallible.
- **Thin evaluation:**
  - a small synthetic dataset;
  - no evaluation with real users;
  - one run per version, so no measure of repeatability;
  - an evaluator whose opportunity matching and missing-information checks are
    keyword heuristics.

**With more time, in this order:**
1. Measure variance with 5 to 10 runs per scenario.
2. Write more held-out scenarios, ideally drafted by someone else.
3. Recognize subsets of the same log, so filtered counts stop blocking a total.
4. Run a deterministic check on whether a qualifier modifies the value itself.
5. Give consultants a guided reconciliation step ("which of these is the monthly
   volume?") instead of a technical note.
6. Test with three to five real consultants.

**For production**, also: a live-validated Anthropic path, PDF and DOCX input,
persistence and an audit log, access control for client data, and data-retention
terms with the model provider.

**What I am least sure about:** whether consultants would accept this much
abstention. In the frozen runs most opportunities came back "needs information".
I believe that is the right default for their accountability, but I have not
tested it with them.