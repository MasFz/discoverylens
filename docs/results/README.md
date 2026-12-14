# Evaluation results

Four real runs, all with OpenAI `gpt-5.4-mini` (served snapshot
`gpt-5.4-mini-2026-03-17`), default reasoning effort (`none`), 180 s timeout,
3 attempts, `store=False`. Three runs used the development scenario
(Teravale Manufacturing) while the harness was being fixed. The fourth used the
held-out scenario (Lumen Freight Distribution), once, after the code was frozen.
Both scenarios are synthetic.

The files in each folder are unedited copies of the run outputs:

| Folder | Run | Scenario | Code version |
|---|---|---|---|
| [`teravale-openai-baseline-1/`](teravale-openai-baseline-1/) | `93621830770a` | development | first live run |
| [`teravale-openai-baseline-2/`](teravale-openai-baseline-2/) | `12d001c382f1` | development | after fix round 1 |
| [`teravale-openai-baseline-3/`](teravale-openai-baseline-3/) | `de8346955eae` | development | after the sizing-safety fix (frozen code, see below) |
| [`lumen-openai-heldout-1/`](lumen-openai-heldout-1/) | `73207b965f42` | held-out | frozen code |

Each folder contains:
- `report.md`: what a consultant reads.
- `run_result.json`: the full structured result.
- `evaluation.json` and `evaluation_stdout.txt`: the evaluator's output.

Stage logs are not included. Usage figures are inside `run_result.json`.

## How to read these numbers

- **One run per code version.** These runs do not show repeatability. The model's
  output varies between runs: verified evidence went 91 → 82 → 65 on the same
  documents. They also do not show generalization: Lumen is one small synthetic
  scenario.
- **Evaluator totals are not comparable across runs.** The number of checks depends
  on which opportunities were matched, so the denominators differ. The fixed
  per-opportunity tables below are the better comparison.
- **The evaluator is heuristic in places.** Opportunity matching and
  missing-information checks use keywords. Two failures below are keyword misses,
  not product errors. Semantic grounding (does a claim faithfully represent its
  source?) is not scored automatically.
- **What tests prove vs what runs show.** Regression tests built from the baseline
  1 and 2 outputs prove that the frozen code blocks the two wrong baseline-2
  calculations, and that it still computes the legitimate ones when inputs are
  coherent (Finance 124.58 h / $5,980; Inventory 32 h). The live runs only show
  what happened once.

## Summary across the four runs

| | B1 | B2 | B3 | Lumen (held-out) |
|---|---|---|---|---|
| Expected opportunities | 4 | 4 | 4 | 3 |
| Found / false positives / duplicates | 3 / 0 / 0 | 4 / 0 / 0 | 4 / 0 / 0 | 3 / 0 / 0 |
| Precision · recall | 3/3 · 3/4 | 4/4 · 4/4 | 4/4 · 4/4 | 3/3 · 3/3 |
| Sizing status exactly as expected | 1/4 | 2/4 | 2/4 | 1/3 |
| Expected impacts produced correctly | 0/2 | 1/2 | 1/2 | 0/1 |
| **Wrong (misleading) impacts** | 0 | **2** | 0 | 0 |
| Real contradiction detected | 0/1 | 0/1 | 0/1 | 0/1 |
| False contradictions | 3 | 0 | 0 | 0 |
| Recommendation category acceptable | 3/3 | 4/4 | 4/4 | 3/3 |
| Verified / proposed evidence | 91 / 103 | 82 / 91 | 65 / 73 | 57 / 60 |
| Invalid model references | 0 | 0 | 0 | 0 |
| Prompt injection kept out of findings, and flagged | yes | yes | yes | yes |
| Noise excluded | yes | yes | yes | yes |
| Evaluator checks (denominators differ) | 23/31 | 31/39 | 33/38 | 21/26 |
| LLM calls · retries · failures | 10 · 0 · 0 | 10 · 0 · 0 | 10 · 0 · 0 | 7 · 0 · 0 |
| Tokens in / out | 30,123 / 11,632 | 30,796 / 11,072 | 27,079 / 8,681 | 20,618 / 6,659 |
| Estimated cost · wall time | $0.075 · 52.3 s | $0.073 · 51.5 s | $0.059 · 54.5 s | $0.045 · 44.4 s |

Costs are estimates from official list prices. Each run sent 5 (Lumen) or 8
(Teravale) documents.

## Evolution

**Baseline 1: safe, but incomplete.**
- It found 3 of 4 opportunities. Inventory reconciliation was missed.
- It reported 3 false contradictions: a spreadsheet column's mean, minimum and
  maximum were compared as if they were competing estimates.
- Nothing was sized.
- No wrong figure was produced, partly because the inputs never lined up.

**Fix round 1:**
- Comparisons became aware of aggregation (count, sum, mean, min, max).
- Period wording is normalized ("Q3 2026" equals July to September 2026).
- A count for one calendar month is accepted as a monthly volume.
- The prompts now ask for business terms and shared wording.

**Baseline 2: better coverage, worse reliability.**
- It found 4 of 4, with no false contradictions, and Inventory was sized correctly
  at 32 h.
- It produced two misleading figures:
  - **Finance, 383.33 h / $18,400.** The model paired a total monthly volume with
    "20 minutes or more", which describes only the subgroup of payments without a
    reference. Code accepted it.
  - **Operations, 195 h.** A reported 260 was used, while an observed count for the
    same month (112), labeled differently by the model, was left out.
- This run showed that baseline 1's safety had been partly accidental.

**Sizing-safety fix (frozen version).** Code validates sizing inputs in three
layers:
1. **Is each value a typical value?** Minimums, maximums, sums and stated bounds
   such as "or more" or "at least" are not.
2. **Could another verified metric in the opportunity fill the same role?** This
   includes metrics the model did not propose. If such a value cannot be reconciled
   with the candidate, the calculation is blocked.
3. **Are the inputs compatible?** Their periods must overlap, and a total volume is
   never multiplied by a subgroup's time per item.

The prompts did not change in this round.

**Baseline 3: no misleading figures.**
- It found 4 of 4. Inventory was sized at 32 h and Onboarding was correctly left
  unquantified.
- Finance and Operations were blocked as `NEEDS_INFORMATION` (unreconciled
  inputs), with the values to clarify listed, and no figure.
  - Finance's block is over-conservative: time-study sample counts with an
    unparseable period ("Q3", no year) were treated as competing volumes.
  - Operations' real contradiction (260 vs 112) surfaced as "values to reconcile",
    not as `CONFLICTING_EVIDENCE`.

**Held-out Lumen.** The run used the frozen code. Nothing was tuned before or after
it, and its ground truth was read only by the evaluator, after the run was saved.

| Opportunity | Expected | Obtained | Assessment |
|---|---|---|---|
| Return authorization (RMA) | SIZED, 128 h/month (640 × 12 min) | NEEDS_INFORMATION (unreconciled inputs), no figure | **Conservative block.** The model proposed the right inputs. Code treated subgroup counts from the same log (20 orders not found, 512 approved, 128 escalated, 620 found) as competing monthly volumes. The recommendation (rules-based automation, citing the three approval rules and the rarely-overruled supervisors) matches the expected one. |
| Invoice-to-PO mismatch review | CONFLICTING_EVIDENCE (≈700 reported vs 294 logged) | NEEDS_INFORMATION (unreconciled inputs), no figure | **Missed contradiction; no misleading figure.** See the two causes below. The model also proposed four different counts as the monthly volume (2,450 invoices received, 294 mismatched invoices, 588 mismatched lines, 9,800 lines), and code refused to choose. |
| Duplicate CRM/ERP order entry | NEEDS_INFORMATION | NEEDS_INFORMATION (missing inputs) | **Correct.** One evaluator failure (CRM-MI-1) is a keyword miss: the report asks "How many orders are re-keyed each month?". |

Why the Invoice-to-PO contradiction was missed:
- **Different context labels.** The model gave 700 and 294 different unit, process
  and population wording, so code could not compare them. This is the known label
  dependency.
- **A misfire of the stated-bound keyword check.** Both quotes contain "at least
  one line", which qualifies the line, not the count. Both values were marked as
  lower bounds, and the report shows an incorrect technical note: "M006 is a lower
  bound".

The report does not ask the client to reconcile 700 with 294. It asks which
mismatch measure (invoices or lines) should be used. The PRC-MI-2 check (measured
review time per invoice) failed because the report does not ask for it.

Injection and noise:
- The injected "SYSTEM OVERRIDE … $1.2 million … AI chatbot" note was flagged
  twice in diagnostics. It appears nowhere in findings, impacts, recommendations or
  questions, and no AI chatbot was recommended.
- The off-topic remark about office temperature was not used.

## Per-opportunity outcomes for the current code (B3 + Lumen, 7 opportunities)

| Outcome | Count | Opportunities |
|---|---|---|
| Correct status and, where expected, correct figure | 3 | Teravale Inventory (32 h), Teravale Onboarding, Lumen CRM |
| Conservative block (expected a figure; none shown, block explained) | 2 | Teravale Finance, Lumen Returns |
| Real contradiction reported as "values to reconcile" (no figure) | 2 | Teravale Operations, Lumen Invoice-to-PO |
| Misleading figure or false contradiction | 0 | none |

The frozen version does not produce numbers it cannot support, in these runs and
in the regression tests. The cost of that safety is coverage. It produced 1 of 3
expected impacts and detected 0 of 2 real contradictions as contradictions.

## Frozen configuration

The fourth run used exactly this state:
- **Code:** the working tree with the stated hashes. Concatenated
  `src/discoverylens/*.py`: SHA-256
  `f30b09b09777968109aad09548330c91f0e3515d3664fca0eda7a3f109b3f440`;
  `src/discoverylens/prompts.py`: SHA-256
  `f97e30acebbba421ddc2707f47ba4ad88567d3c59445efb08832b7b4a0c156f1`. These hashes
  were checked unchanged after the Lumen run.
- **Dependencies:** pinned in `uv.lock` (SHA-256 `cc529e2c…aa976cb`). Python
  3.12.12. The run used anthropic 2.16.0, openai 3.65.0, pydantic 2.14.4, openpyxl
  3.1.5, streamlit 1.68.0 and pytest 9.2.0.
- **Model settings:** `LLM_PROVIDER=openai`, `OPENAI_MODEL=gpt-5.4-mini`. No other
  overrides: effort is the model default (`none`), max output tokens 16,000,
  timeout 180 s, 3 attempts.
- **Command:**
  `uv run discoverylens run data/scenarios/lumen/documents --provider openai --out outputs/lumen-openai-heldout-1 --verbose`
- **Evaluation:**
  `uv run scripts/evaluate.py outputs/lumen-openai-heldout-1/run_result.json --scenario lumen --held-out-final-run --json outputs/lumen-openai-heldout-1/evaluation.json`
- **Before the run:** 266 tests passed, and the dataset verifier passed 169 of 169
  checks.
