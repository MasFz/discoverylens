# DiscoveryLens

DiscoveryLens turns a client's raw discovery material into a short register of
operational pain points. The material can be interview notes, procedure write-ups
and spreadsheet exports. Each entry cites its sources, states what is known and
unknown, gives a code-calculated effort figure only when the inputs support it, and
proposes a hypothesis to review.

It is built for business consultants and discovery analysts in the first weeks of an
engagement. It is a prototype for the RadHires Harness Challenge. All data in this
repository is synthetic.

Design rationale: [`DESIGN.md`](DESIGN.md). Technical detail:
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Real evaluation results:
[`docs/results/`](docs/results/).

## The problem

After discovery interviews, a consultant has a pile of notes and spreadsheets and
needs to answer three questions:
- Where is the operational pain?
- How big is it?
- What should be done about it?

Doing this by hand takes days, and it is easy to get wrong in ways that matter:
- a number is quoted without its source;
- two people's figures disagree and nobody notices;
- an estimate gets multiplied by the wrong volume.

A general chatbot makes the last problem worse: it produces fluent, confident
figures with no audit trail.

**Value.** DiscoveryLens drafts the opportunity register in about a minute. It
traces every finding to a line or a computed spreadsheet fact, and it refuses to
put a number on an opportunity when the evidence does not support one. The
consultant reviews and decides. The tool never presents its output as a
conclusion.

## What it does

- **Reads** `.txt`, `.md` and `.xlsx` files. Spreadsheets are profiled by code
  (counts, sums, means, per-month counts) so the model can cite computed facts
  instead of guessing.
- **Extracts** pains, context and metrics with an LLM. Every claim must quote the
  source or cite a profiler fact. Code checks each citation and rejects claims that
  fail.
- **Groups** verified evidence into opportunities, one LLM call.
- **Compares** metrics deterministically. Figures that describe the same thing
  (same measure, unit, period, scope, process and population) are checked for
  contradictions. Figures that cannot be compared are never treated as
  contradictory.
- **Sizes** current-state effort in code (volume × minutes per item, or people ×
  hours) only when the inputs are typical values, compatible with each other and
  not contested by other evidence. Otherwise it says why, and what to ask the
  client.
- **Recommends** one of four categories, with rationale and cited evidence:
  - process fix
  - deterministic automation
  - AI-assisted
  - needs more discovery

  Recommendations are labeled as hypotheses.
- **Gates** the output. A deterministic quality gate withholds figures that are not
  traceable to verified evidence and checks references and arithmetic.
- **Reports** in a Streamlit app, with Markdown and JSON exports and a diagnostics
  section (tokens, latency, cost, rejected claims, security flags).

## Quick start

Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12+ if needed.

```
git clone <this repository>
cd discoverylens
uv sync
uv run pytest                          # offline: no API key, no network
uv run streamlit run app.py            # opens http://localhost:8501
```

### Demo mode (no API key)

Demo mode is selected automatically when no key is configured; you can also pick
**Demo (sample data, mocked AI responses)** under **Settings** in the sidebar.
1. Click **Analyze discovery materials**.
2. Review the opportunities.
3. Export the report.

Demo mode runs the synthetic Teravale sample through the real deterministic harness:
- loading and spreadsheet profiling;
- citation verification and quarantine;
- comparison, sizing and the quality gate;
- the report.

Only the three model calls are replaced, by hand-written fixtures in
`discoverylens_demo/`. Every screen and export says so. **Demo output tests the
harness and the interface. It says nothing about model quality.**

### Live mode (OpenAI or Anthropic)

```
cp .env.example .env    # then set OPENAI_API_KEY (or ANTHROPIC_API_KEY)
uv run streamlit run app.py
```

In the sidebar, choose **Live analysis (real AI model)** and the provider. Then upload
documents or click **Add sample documents**, and click **Analyze discovery materials**. A key can also be typed into the sidebar. It is kept
in memory for that browser session only.

The same pipeline runs from the command line:

```
uv run discoverylens run data/scenarios/teravale/documents --provider openai --verbose
uv run discoverylens run data/scenarios/teravale/documents --provider anthropic --rate 48
```

- Output: `outputs/<run_id>/run_result.json` and `outputs/<run_id>/report.md`. Use
  `--out <dir>` to choose the folder.
- `--rate` is an optional loaded hourly cost, labeled as a user assumption.
- `--tolerance` sets the comparison tolerance (default 0.15).
- Exit code: 0 complete, 2 partial, 1 failed.
- One Teravale run costs about US$0.06 with `gpt-5.4-mini`.

**Why OpenAI for the evaluations.** The harness was designed against the Anthropic
API. The temporary Anthropic key requested for the challenge was not available, so a
small OpenAI adapter was added and all real evaluations ran on OpenAI `gpt-5.4-mini`
with a personal key. Both providers share the same interface, prompts, schemas and
validation. The Anthropic adapter is covered by offline tests but **has not been run
against the live API**.

Live mode never falls back to mocked responses or to the other provider. If the API
fails, the run is reported as FAILED or PARTIAL with the reason.

### Configuration

Settings are read from the environment, then from `.env` (gitignored; it never
overrides real environment variables). Keys are never printed, logged or written to
results.

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai` or `anthropic` (the sidebar and `--provider` override it) |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | none | Key for the selected provider |
| `OPENAI_MODEL` | `gpt-5.4-mini` | OpenAI model ID |
| `DISCOVERYLENS_MODEL` | `claude-opus-5-5` | Anthropic model ID |
| `DISCOVERYLENS_MAX_TOKENS` | `16000` | Max output tokens per call |
| `DISCOVERYLENS_TIMEOUT_S` | `180` | Per-request timeout (seconds) |
| `DISCOVERYLENS_MAX_ATTEMPTS` | `3` | Attempts for transient errors |
| `DISCOVERYLENS_EFFORT` | model default | Reasoning or effort level (`gpt-5.4-mini` default: `none`) |
| `DISCOVERYLENS_REFUSAL_FALLBACK` | `1` | Anthropic only: server-side fallback on refusal; `0` disables |
| `DISCOVERYLENS_PRICE_*_PER_MTOK` | unset | Price override, in USD per million tokens. `gpt-5.4-mini` prices are built in; other models report cost as "unknown". |

## Tests and evaluations

```
uv run pytest                                  # 266 offline tests (mocked models, no network)
uv run scripts/verify_synthetic_data.py        # checks the synthetic dataset against its ground truth
uv run scripts/evaluate.py outputs/<run_id>/run_result.json --json outputs/<run_id>/evaluation.json
```

`evaluate.py` scores a run against the development scenario (Teravale) by default.
Lumen (`data/scenarios/lumen`) is a held-out scenario. The evaluator refuses to
score it unless `--scenario lumen --held-out-final-run` is passed. Ground-truth
files are read only by these two scripts, never by the application or its prompts.

## Architecture in one paragraph

DiscoveryLens is a linear Python pipeline:

```
ingest → profile → security scan → extract (LLM) → verify → quarantine
       → consolidate (LLM) → compare → size → recommend (LLM) → quality gate → report
```

The LLM is used only where meaning must be read: extracting claims, grouping them,
labeling metric context, proposing sizing roles and drafting recommendations.
Everything checkable is done by code: citations, provenance labels, comparisons,
arithmetic, eligibility of sizing inputs, figure traceability and run status.

Model output always uses a strict JSON schema and is validated with Pydantic. Each
item is a proposal that code accepts, rejects or blocks, and every decision is
recorded. Details: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Real results

These are four live runs with `gpt-5.4-mini`. Full artifacts and the comparison are
in [`docs/results/`](docs/results/).

| Run | Scenario | Found | Expected impacts | Wrong figures | False contradictions | Real contradiction flagged | Cost |
|---|---|---|---|---|---|---|---|
| [Baseline 1](docs/results/teravale-openai-baseline-1/report.md) | development | 3/4 | 0/2 | 0 | 3 | 0/1 | $0.075 |
| [Baseline 2](docs/results/teravale-openai-baseline-2/report.md) | development | 4/4 | 1/2 | **2** | 0 | 0/1 | $0.073 |
| [Baseline 3](docs/results/teravale-openai-baseline-3/report.md) (frozen) | development | 4/4 | 1/2 | 0 | 0 | 0/1 | $0.059 |
| [Lumen](docs/results/lumen-openai-heldout-1/report.md) (frozen) | held-out | 3/3 | 0/1 | 0 | 0 | 0/1 | $0.045 |

In all four runs:
- prompt injection was flagged and kept out of findings;
- noise was ignored;
- no model reference was invalid.

With the frozen code, the tool produced no misleading figure, but it is
conservative. It sized 1 of 3 expected impacts, and it reported both real
contradictions as "values to reconcile" rather than as contradictions. One run per
version proves neither repeatability nor generalization.

## Real vs simulated

| Real | Simulated or stubbed |
|---|---|
| The whole pipeline, CLI and Streamlit app | All documents: two synthetic companies (Teravale, Lumen) |
| Live OpenAI calls (four evaluated runs) | Demo mode's model responses (hand-written fixtures) |
| Citation verification, comparison, sizing, quality gate, reports, exports | Ground truth, written by the author for evaluation |
| Usage, latency and cost measurement | No user research: the problem framing comes from consulting experience |
| Anthropic adapter (offline tests only; no live run) | |

## Known limitations

- **Labels decide comparability.** Comparison depends on the model labeling each
  metric's context consistently. Real contradictions were reported as "values to
  reconcile" instead of contradictions in both scenarios.
- **Over-conservative blocking.** Sizing can be blocked too eagerly, for example by
  subgroup counts from the same log or by an unparseable period ("Q3" without a
  year). No figure is shown, but a legitimate one may be missing.
- **English-only keyword heuristics.** Stated-bound and subgroup detection are
  English keyword heuristics. In the held-out run, "at least one line" was misread
  as a lower bound on the count it describes.
- **Technical block messages.** They list metric IDs and raw labels such as "rows".
- **Unsupported inputs:**
  - no unit or period conversion (annual to monthly, per day to per month);
  - numbers written as words are not accepted as metrics;
  - no PDF or DOCX input or export.
- **Citations are checked, meaning is not.** Citation verification proves that a
  quote exists. Whether a claim faithfully represents it is not checked
  automatically.
- **Small evidence base:**
  - two small synthetic scenarios;
  - one live run per code version;
  - no study with real users.
- **Session-only app.** No persistence (results last for the browser session), no
  cancellation of a running analysis, no authentication.

## Other commands

```
uv run scripts/generate_synthetic_data.py   # regenerates the synthetic workbooks (already committed)
```
