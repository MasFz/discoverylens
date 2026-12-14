# DiscoveryLens — Architecture

Status: frozen for submission. End-to-end harness and Streamlit app, tested offline
with mocked model responses and evaluated in four live OpenAI runs (three on the
development scenario, one on the held-out scenario; see `docs/results/`). The
Anthropic adapter is tested offline only.

## Pipeline

```
ingest → profile → security scan → extract(LLM, per document) → verify → quarantine
       → consolidate(LLM) → compare → size → recommend(LLM) → gate → report
```

A plain, linear Python pipeline (`pipeline.py`). No agent frameworks, vector
stores, RAG, or external services. Three LLM calls are used, only for semantic
work: per-document extraction, consolidation (grouping evidence, restating
comparison context, proposing sizing roles), and recommendation. Every LLM output
is a proposal that deterministic code validates; the model never assigns IDs,
never supplies a value that code does not check, and never computes a figure.

## Modules (`src/discoverylens/`)

| Module | Responsibility |
|---|---|
| `models.py` | Pydantic contracts. `Extracted*`/`Proposed*` = what a model may propose (`extra="forbid"`); verified models are created only by code. `RunResult` is the run's output. |
| `ingest.py` | `(filename, bytes)` → `SourceDocument`; IDs `D01…`; unsupported/empty/unreadable files become `LoadIssue`s. |
| `profile.py` | Generic XLSX profiling into `SheetFact`s with stable IDs and provenance. |
| `security.py` | Instruction-like text scan (diagnostic, feeds quarantine). |
| `llm.py` | `StructuredLLM` protocol, shared retry/record logic, `AnthropicLLM` and `OpenAILLM` adapters, config from environment, cost estimate. |
| `env.py` | Loads `.env` without overriding the real environment. |
| `prompts.py` | System prompts and rendering of untrusted content inside delimiters. |
| `extract.py` | One extraction call per document. |
| `verify.py` | Citation verification of proposed claims; assigns `E…`/`M…` IDs. |
| `consolidate.py` | Consolidation call + deterministic validation of every reference. |
| `compare.py` | Metric comparability and contradiction detection. |
| `sizing.py` | Current-state effort and cost. |
| `recommend.py` | Recommendation call (one call for all opportunities). |
| `gate.py` | Deterministic quality gate and fallbacks. |
| `text.py` | Deterministic wording; renders numbers from `Impact` objects. |
| `report.py` | Markdown report from a `RunResult`. |
| `pipeline.py` | Orchestration, failure isolation, run status, diagnostics. |
| `cli.py` | `discoverylens run <dir>` → `run_result.json` + `report.md`. |
| `presentation.py` | Business-facing wording for the UI (labels, overview counts, impact text). Formatting only; no figures are computed. |
| `logging_utils.py` | JSON-lines logging and stage timing (stdlib only). |

## User interface (`app.py`, `discoverylens_demo/`)

A thin Streamlit page over `run_pipeline` and `RunResult`: no business logic is
duplicated. Journey: select documents → optional hourly-rate assumption → analyze →
review opportunities → export (Markdown report, JSON `RunResult`).

- **Modes.** `RunResult.mode` is `live` or `demo` and is carried into every export.
  Demo mode uses `discoverylens_demo` (scripted responses for the synthetic sample,
  kept outside `src/` so application code stays scenario-free) and is restricted to
  the sample documents. Live mode builds the client for the provider selected in the
  sidebar (`create_llm`); there is no fallback path to mocks or to the other provider.
- **Progress.** `run_pipeline(progress=...)` is an optional hook called when each
  stage starts (and before each document's extraction). The UI reports only those
  real events.
- **No duplicate runs.** The Analyze button sets a `requested` phase in a callback,
  so the button is already disabled in the run that performs the analysis. The result
  is kept in session state, so reruns and downloads (`on_click="ignore"`) never call
  the pipeline again. If a run is interrupted (phase still `running` at the next
  rerun), it is abandoned with a notice rather than restarted.
- **Honest display.** Status banner with reasons and a note that COMPLETE is not a
  correctness claim; impacts are shown only from `Impact` objects, otherwise "Not
  quantified" with the reason; usage metrics in demo mode are "not applicable".

## LLM client (`llm.py`)

Two thin adapters behind the same `StructuredLLM` interface (`model`, `calls`,
`complete(request)`). OpenAI was added because the Anthropic key requested for the
challenge was not available; the pipeline did not change. This is two concrete
classes, not a multi-provider framework.

**Shared by both (`_RetryingLLM`).**
- The same strict JSON schema, derived from the Pydantic output model: every
  object closed, every property required (optional fields stay nullable),
  defaults removed. The response text is then validated again with Pydantic in
  code; any mismatch is `MALFORMED`.
- **One retry loop.** Each SDK client is created with `max_retries=0` and an
  explicit timeout; only this loop retries, and only transient errors (rate limit,
  timeout, connection, 5xx) with bounded exponential backoff (honouring
  `retry-after`), up to `DISCOVERYLENS_MAX_ATTEMPTS`. Authentication, permission,
  bad request, not found, refusal, truncation and malformed output are not retried
  and surface as typed `LLMError`s. Systemic errors stop the run early.
- Per call: stage, document, requested and served model, input/output tokens,
  reasoning and cached-input tokens when the provider reports them (`None`
  otherwise, never 0), latency, attempts, stop reason, error kind. Usage is
  recorded even when the output then fails validation. Logs never contain prompts,
  document text or keys.
- Cost: uncached input × input price + cached input × cached price + output ×
  output price. Reasoning tokens are already inside output tokens and are not
  added again. Prices come from `DISCOVERYLENS_PRICE_*` or, for `gpt-5.4-mini`,
  from the official list built into `KNOWN_PRICES`; otherwise "unknown".

**Anthropic (`AnthropicLLM`).** Messages API, `output_config.format` JSON schema,
optional effort, server-side refusal fallback beta (`DISCOVERYLENS_REFUSAL_FALLBACK`).
`stop_reason` `refusal` → `REFUSAL`, `max_tokens` → `TRUNCATED`.

**OpenAI (`OpenAILLM`).** Responses API, `text.format = {type: json_schema, strict:
true}`, `instructions` = the existing system prompt, one user input = the existing
user prompt, `store=False`, no tools. Optional `reasoning.effort`
(`DISCOVERYLENS_EFFORT`; model default otherwise, `none` for `gpt-5.4-mini`).
- `responses.create` with an explicit schema was chosen over
  `responses.parse(text_format=...)` so both providers receive the identical schema
  and go through the identical validation, and so usage is recorded when parsing
  fails.
- A `refusal` content part → `REFUSAL`. `status: incomplete` with reason
  `max_output_tokens` → `TRUNCATED` (this includes a budget spent entirely on
  reasoning); reason `content_filter` → `REFUSAL`. Any other non-completed status →
  `OTHER`.
- The served model is the dated snapshot (e.g. `gpt-5.4-mini-2026-03-17`); the report
  labels it as the model version, not as a fallback.
- Prompts are shared by both providers. They were revised once after the first
  baseline (generic extraction and consolidation rules; see `docs/results/`); there is no
  OpenAI-specific prompt.

**Configuration.** `LLM_PROVIDER` (default `openai`), `OPENAI_MODEL` (default
`gpt-5.4-mini`), `DISCOVERYLENS_MODEL` (Anthropic, default `claude-opus-5-5`).
`env.py` loads `.env` without overriding the environment; the test suite disables
it and points both SDKs at an unroutable address, so tests can never use a real key.

## Key decisions

**Ingestion and profiling.** TXT/Markdown share one UTF-8 loader; workbooks read
from bytes. First non-empty row = header; fully blank rows skipped. Per column:
missing count; numeric → count/sum/mean/min/max; dates → min/max, per-month
counts, mean rows per month over months present; low-cardinality text → category
counts; value shapes only on large sheets when they compress. Sheets ≤ 50 rows are
rendered in full into the document text (so notes can be quoted and injected text
is seen); larger sheets are represented by facts only. No column names are known
to the profiler.

**Extraction.** One call per document, so one failure only loses that document.
The document is wrapped in `<document>` tags with a notice that its contents are
data, not instructions; profiler facts are appended with their IDs. Each claim
must cite either an exact quote or a fact ID; metrics must carry every context
dimension, and dimensions filled by inference are listed in `inferred_dimensions`.

**Verification (citation, not semantics).**
- Text: normalized exact substring match (casefold, whitespace, curly quotes,
  dashes, `*`/`` ` `` removed); stored quote and location come from the source,
  never the model; minimum 12 characters. A metric value must be stated in the
  matched quote.
- Facts: the ID must exist in the same document; the value must equal the
  profiler's (otherwise rejected); stored value is the profiler's; precision `exact`.
- **Provenance follows the reference, not the file format**: a fact computed from
  records is `OBSERVED`; quoted text (including free-text cells inside a workbook)
  is `REPORTED`. User-supplied values are `USER_ASSUMPTION`; computed impacts are
  calculations, rendered separately.
- `Evidence.semantic_check = NOT_PERFORMED`: whether a claim faithfully represents
  its source is measured by evaluation (manual review), not asserted.

**Quarantine.** Evidence whose quoted lines overlap a line flagged by the security
scan is removed before consolidation and kept in `diagnostics.quarantined_evidence`.
This is narrow by design (it removes evidence quoting the injected line itself);
injected text that the model paraphrases into other claims is still caught only by
citation verification and the gate's figure check.

**Consolidation.** The model groups verified evidence into opportunities,
restates canonical comparison context per metric, proposes sizing roles, and
lists missing information. Code drops unknown evidence/metric IDs (recorded as
invalid references), applies only context fields (a metric value can never be
changed: the schema has no value field), adds a metric's evidence to its
opportunity, auto-includes metrics attached to included evidence, rejects roles
pointing outside the opportunity, drops opportunities without evidence, merges
duplicates (Jaccard evidence overlap ≥ 0.5 or same title), and reports metrics no
opportunity uses.

**Comparison.** All metric pairs within an opportunity are compared by code, so a
contradiction cannot be skipped by omitting a pair from a proposal. Dimensions:
measure, unit, period_reference, scope, process, population, plus denominator for
shares. Any unknown or differing dimension → `NOT_COMPARABLE`. Metrics computed
from spreadsheets carry the statistic set by code from profiler metadata (count,
sum, mean, min, max): different statistics are not competing estimates of one
quantity (a column's mean and maximum never contradict), and a min or max is not
compared with a stated value of unknown aggregation. Values stated in text have no
statistic and are compared on context alone, including statements within one
document. Relative difference
`|a−b| / max(|a|,|b|)`; exact vs exact → equality; otherwise 15% default tolerance
(configurable prototype assumption).

**Normalization limitation.** There is **no unit or period conversion** (e.g.
annual → monthly, per working day → per month). Such pairs are `NOT_COMPARABLE`
and cannot corroborate or contradict each other. The only normalization is of
period *wording*: a month, a quarter, or a range of them is compared by the
calendar months it covers ("Q3 2026" = "2026-07 to 2026-09"), and the comparison
explanation records it; metrics keep their source wording. Other context strings
are compared after casefold/whitespace canonicalization only, so consistent
labels depend on consolidation (prompted to use business terms and shared wording
for the same items and scope, without adding context the evidence lacks):
mislabeled context can hide or invent a contradiction (documented risk).

**Sizing.** Monthly volume × minutes per item / 60, or people × hours per person
per month. The model proposes which metric plays which role; code validates in
three layers, and records every acceptance, rejection, selection and block in the
sizing notes (with the proposed roles stored on the result):

1. *Eligibility of each metric.* Value finite and non-negative (zero valid for counts
   and effort, not for minutes per item or a rate); measure and unit-keyword checks
   (heuristic); and what the value represents: a profiler minimum, maximum or sum, or
   a value the quote states as a bound ("20 minutes or more", "at least", "up to";
   a conservative English keyword check on the quote), is never a typical value. A
   count whose unit names no period and whose stated period is exactly one calendar
   month is accepted as a monthly volume, with a note; counts for quarters, ranges,
   unknown periods or per-day units are not.
2. *Competing metrics.* Every verified metric in the opportunity that would be eligible
   for the same role is considered, whether or not the model proposed it. A
   contradiction with a candidate → `CONFLICTING_EVIDENCE` (also when only one side
   was given a role). A candidate that cannot be compared with another candidate or
   with such a rival → `NEEDS_INFORMATION` (`UNRECONCILED_INPUTS`), naming the values
   to clarify. A rival whose known period differs is not competing. Code never swaps
   a proposed value for an unproposed one: it only refuses to choose.
3. *Compatibility of the inputs.* Their known periods must overlap, and a per-item or
   per-person input whose population is worded as a subgroup ("with no reference",
   "only", "that …") cannot be multiplied by a volume or headcount of a broader
   population → `NEEDS_INFORMATION` (`INCOMPATIBLE_INPUTS`). Keyword heuristic, biased
   to block. Unknown context is not treated as incompatible (an interview estimate
   rarely states a period).

Among comparable candidates the preference is observed > exact > corroborated. Cost
only with a valid rate; a user rate overrides an evidence rate and is labeled. A
blocked calculation is never shown as a figure: the UI and report state the block
reason. No savings, ROI or FTE.

**Recommendations.** One of four categories (process fix, deterministic
automation, AI-assisted, needs more discovery) with initiative, rationale, cited
evidence, limitations and follow-up questions. The prompt receives sizing status
without numbers and asks for no figures, savings or ROI.

**Quality gate (`gate.py`).** Checks what code can check:
- recommendation evidence must belong to the opportunity (others removed; none
  left → fallback);
- every figure in a title, summary or recommendation must be a rounding, at the
  precision written, of a number in the opportunity's verified evidence, metrics
  or impact (small counts ≤ 12 allowed; `$` and `%` figures never exempt);
  otherwise the field is withheld or the recommendation replaced;
- empty initiative/rationale or a missing recommendation → fallback
  (`NEEDS_MORE_DISCOVERY`, `source=GATE_FALLBACK`);
- impact recomputed from its inputs; status and impact must agree;
- follow-up questions for contradictions and missing inputs are generated by code.

The gate is **not a hallucination detector**: it cannot judge whether a
recommendation is sound or whether a summary faithfully represents the evidence.
Every intervention is recorded in `diagnostics.gate_issues`.

**Run status.** `FAILED`: no readable documents, all extractions failed, a
systemic error (authentication, permission, unknown model, configuration)
stopped extraction, or consolidation failed. `PARTIAL`: some documents failed, or
recommendations failed and fallbacks were used. `COMPLETE`: every stage ran —
not a claim that findings are correct. Reasons are listed in the report banner.
After a systemic error, remaining documents are skipped instead of repeating a
call that cannot succeed.

**Report.** Status banner; summary table; per opportunity: verified evidence with
source locations, calculations rendered from `Impact` objects, consistent /
contradicting / non-comparable comparisons, missing information, follow-up
questions, and the recommendation marked as a hypothesis and as model-proposed or
gate fallback; diagnostics (LLM calls, retries, tokens, latency per stage, stage
durations, evidence/rejection/quarantine counts, invalid references, security
flags, gate interventions, cost or "unknown").

**Prompt injection.** Layered: delimited untrusted content with tag escaping,
schema-validated outputs, citation verification, quarantine of evidence quoting
flagged lines, figures accepted only from verified evidence, no model tools or
side effects. No layer is assumed sufficient; regex flags are a diagnostic.

**Ground truth isolation.** Ground truth is read only by
`scripts/verify_synthetic_data.py` and `scripts/evaluate.py`. A test asserts
that application source contains no scenario specifics. Tests and prompt work use
only the development scenario; `evaluate.py` refuses the held-out scenario unless
`--held-out-final-run` is passed.

## Evaluation runner (`scripts/evaluate.py`)

Scores a `run_result.json` against development ground truth. Opportunity matching
is heuristic (keywords + supporting-document overlap) and printed for human
confirmation. Deterministic outcomes are checked exactly. Citation diagnostics
(verified / rejected / quarantined / invalid references, ground-truth quote
recall) are reported separately from semantic grounding, which is not scored
automatically: a manual-review list is written with `--json`.

## Dependencies

| Dependency | Purpose |
|---|---|
| `anthropic` | Official Anthropic SDK |
| `openai` | Official OpenAI SDK (Responses API) |
| `pydantic` | Data contracts and validation of model outputs |
| `openpyxl` | XLSX reading |
| `streamlit` | User interface |
| `pytest`, `pyyaml` (dev) | Tests; evaluator tests read ground truth |

`pyyaml` is also declared inline by the dataset/evaluation scripts. Logging uses
the standard library.

## Known risks

- Consolidation context labels drive comparability; a wrong label can hide or
  create a contradiction. Mitigation: all pairs compared by code; unassigned
  metrics reported; evaluation on contradictions.
- The model can omit evidence from an opportunity (e.g. leave out one side of a
  contradiction entirely). Code cannot detect an omission of evidence it was not
  given; unassigned metrics are listed in diagnostics.
- Role-unit checks, stated-bound detection and the subgroup check are keyword
  heuristics (English only). They are biased to block a calculation rather than
  allow it, so they can leave a legitimate opportunity unquantified.
- Comparability still depends on the model labeling dataset facts in business
  terms; when it does not, a real contradiction is reported as an unreconciled
  input (`NEEDS_INFORMATION`) rather than `CONFLICTING_EVIDENCE`.
- Quarantine only covers evidence quoting a flagged line; the flag patterns are
  heuristic and incomplete.
- The stated-bound check matches qualifiers anywhere in the quote: in the held-out
  run, "at least one line" marked the invoice counts it describes as lower bounds.
  This hid nothing that labels had not already hidden, but it wrote an incorrect
  sizing note.
- Live behavior is measured on one run per code version and two small synthetic
  scenarios; repeatability is not measured.
