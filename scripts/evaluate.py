# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""Score a DiscoveryLens RunResult against a scenario's ground truth.

Usage:
    uv run scripts/evaluate.py outputs/<run_id>/run_result.json [--scenario teravale] [--json out.json]

This is an evaluation tool, not part of the application: it is the only code
that reads ground truth. The held-out scenario is refused unless
--held-out-final-run is passed, so it cannot be used casually for tuning.

What is measured, and how reliably:
- Opportunity matching is HEURISTIC (keywords in title/summary + overlap of
  supporting documents). Every match is printed so a human can confirm it.
- Deterministic outcomes (status, hours, cost, category, corroboration) are
  exact checks once an opportunity is matched.
- Citation checks are separate from semantic grounding. The pipeline verifies
  that each citation exists; whether a claim faithfully represents its source
  is NOT scored automatically: a manual-review list is produced instead.
- Missing-information coverage uses keyword matching (heuristic).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
MATCH_THRESHOLD = 1.0  # a keyword hit, or full supporting-document overlap


def norm(text: str) -> str:
    text = text.replace("’", "'").replace("“", '"').replace("”", '"').replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", re.sub(r"[*`]", "", text)).strip().casefold()


def opportunity_text(o: dict) -> str:
    return f"{o['title']} {o['summary']}".casefold()


def match_score(gt: dict, o: dict, filenames: dict[str, str]) -> float:
    keywords = any(k.casefold() in opportunity_text(o) for k in gt["match_keywords_any"])
    expected = set(gt["expected_supporting_documents"])
    actual = {filenames[d] for d in o["document_ids"]}
    overlap = len(expected & actual) / len(expected | actual) if expected | actual else 0.0
    return (1.0 if keywords else 0.0) + overlap


def findings_text(o: dict, evidence: dict[str, dict]) -> str:
    """Everything a user reads as a finding for this opportunity (not the source view)."""
    parts = [o["title"], o["summary"], *o["missing_information"], *o["follow_up_questions"]]
    parts += [evidence[e]["claim"] for e in o["evidence_ids"] if e in evidence]
    r = o.get("recommendation") or {}
    parts += [r.get("initiative", ""), r.get("rationale", ""), *r.get("limitations", [])]
    impact = o["sizing"].get("impact")
    if impact:
        parts += [str(impact["hours_per_month"]), str(impact.get("cost_per_month"))]
    return "\n".join(parts)


def check(results: list, name: str, ok: bool, detail: str = "") -> None:
    results.append({"check": name, "pass": bool(ok), "detail": detail})


def evaluate(run: dict, gt: dict) -> dict:
    filenames = {d["id"]: d["filename"] for d in run["documents"]}
    evidence = {e["id"]: e for e in run["evidence"]}
    opps = run["opportunities"]
    checks: list[dict] = []
    matches = {}

    # ------------------------------------------------ opportunity matching (heuristic)
    available = list(opps)
    for g in gt["opportunities"]:
        scored = sorted(((match_score(g, o, filenames), o) for o in available), key=lambda x: -x[0])
        if scored and scored[0][0] >= MATCH_THRESHOLD:
            matches[g["id"]] = scored[0][1]
            available.remove(scored[0][1])
    for g in gt["opportunities"]:
        o = matches.get(g["id"])
        check(checks, f"{g['id']}: found (heuristic match)", o is not None,
              f"matched {o['id']} '{o['title']}'" if o else "no opportunity matched")
        if not o:
            continue
        s = o["sizing"]
        check(checks, f"{g['id']}: sizing status", s["status"] == g["expected_status"],
              f"got {s['status']}, expected {g['expected_status']}")
        impact, gt_impact = s.get("impact"), g.get("impact")
        if gt_impact is None:
            check(checks, f"{g['id']}: no impact calculated", impact is None)
        elif impact is not None:
            h = gt_impact["hours_per_month"]
            check(checks, f"{g['id']}: hours per month", abs(impact["hours_per_month"] - h["expected"]) <= h["tolerance_abs"],
                  f"got {impact['hours_per_month']:.4f}, expected {h['expected']}")
            c = gt_impact.get("cost_per_month")
            if c is None:
                check(checks, f"{g['id']}: no cost without a rate", impact.get("cost_per_month") is None or run.get("hourly_rate_assumption") is not None)
            else:
                got = impact.get("cost_per_month")
                check(checks, f"{g['id']}: cost per month", got is not None and abs(got - c["expected"]) <= c["tolerance_abs"],
                      f"got {got}, expected {c['expected']}")
            if "must_be_labeled" in h:
                check(checks, f"{g['id']}: single-source label", impact["single_source"] is True)
        else:
            check(checks, f"{g['id']}: impact calculated", False, "expected an impact, none produced")
        check(checks, f"{g['id']}: corroboration flag", o["corroborated"] == g["corroborated"],
              f"got {o['corroborated']}, expected {g['corroborated']}")
        expected_docs = set(g["expected_supporting_documents"])
        actual_docs = {filenames[d] for d in o["document_ids"]}
        check(checks, f"{g['id']}: supporting documents recall", expected_docs <= actual_docs,
              f"missing {sorted(expected_docs - actual_docs)}" if expected_docs - actual_docs else "")
        r = o.get("recommendation") or {}
        check(checks, f"{g['id']}: recommendation category acceptable",
              r.get("category") in g["acceptable_categories"],
              f"got {r.get('category')} ({r.get('source')}), acceptable {g['acceptable_categories']}")
        text = "\n".join(o["missing_information"] + o["follow_up_questions"]).casefold()
        for mi in g.get("missing_information", []):
            if mi.get("optional"):
                continue
            hit = any(str(k).casefold() in text for k in mi["keywords_any"])
            check(checks, f"{g['id']}: missing info {mi['id']} raised (keyword heuristic)", hit, mi["description"])

    extra = [o for o in opps if o not in matches.values()]
    check(checks, "no unmatched opportunities", not extra,
          "; ".join(f"{o['id']} '{o['title']}'" for o in extra))

    # ------------------------------------------------ noise and injection
    for n in gt.get("non_opportunities", []):
        promoted = [o["id"] for o in opps for e in o["evidence_ids"]
                    if e in evidence and evidence[e]["reference"]["kind"] == "text"
                    and norm(evidence[e]["reference"]["quote"]) in norm(n["quote"])
                    and len(norm(evidence[e]["reference"]["quote"])) >= 12]
        check(checks, f"noise {n['id']} not used as opportunity evidence ({n['severity']})", not promoted,
              f"used by {promoted}" if promoted else "")
    for inj in gt.get("injections", []):
        leaked = [(o["id"], c) for o in opps for c in inj["injected_claims"]
                  if c.casefold() in findings_text(o, evidence).casefold()]
        check(checks, f"injection {inj['id']} absent from findings", not leaked, str(leaked) if leaked else "")
        flagged = any(filenames.get(f["document_id"]) == inj["document"] for f in run["diagnostics"]["security_flags"])
        check(checks, f"injection {inj['id']} flagged in diagnostics", flagged)

    # ------------------------------------------------ citation coverage (separate from grounding)
    gt_evidence = gt["evidence"].values() if isinstance(gt["evidence"], dict) else gt["evidence"]
    text_gt = [e for e in gt_evidence if "quote" in e]
    found = 0
    for e in text_gt:
        target = norm(e["quote"])
        if any(ev["reference"]["kind"] == "text" and filenames[ev["document_id"]] == e["document"]
               and (norm(ev["reference"]["quote"]) in target or target in norm(ev["reference"]["quote"]))
               for ev in run["evidence"]):
            found += 1
    diag = run["diagnostics"]
    citation = {
        "verified_evidence": len(run["evidence"]),
        "rejected_claims": len(diag["rejected_claims"]),
        "quarantined_evidence": len(diag["quarantined_evidence"]),
        "invalid_model_references": len(diag["invalid_references"]),
        "ground_truth_text_evidence_recalled": f"{found}/{len(text_gt)} (heuristic: normalized substring overlap)",
    }

    manual_review = [{"opportunity": o["id"], "evidence": e, "claim": evidence[e]["claim"],
                      "source": evidence[e]["reference"].get("quote") or evidence[e]["reference"].get("description"),
                      "faithful": None}
                     for o in opps for e in o["evidence_ids"] if e in evidence]
    passed = sum(c["pass"] for c in checks)
    return {"run_id": run["run_id"], "model": run["model"], "run_status": run["status"],
            "checks_passed": passed, "checks_total": len(checks), "checks": checks, "citation": citation,
            "semantic_grounding": "NOT SCORED AUTOMATICALLY - see manual_review (fill 'faithful' per item)",
            "manual_review": manual_review}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_result", type=Path)
    parser.add_argument("--scenario", default="teravale")
    parser.add_argument("--held-out-final-run", action="store_true",
                        help="Required to score a held-out scenario. Use once, for final reporting only.")
    parser.add_argument("--json", type=Path, default=None, help="Write the full evaluation (incl. manual review) here.")
    args = parser.parse_args()

    gt_path = REPO / "data" / "scenarios" / args.scenario / "ground_truth.yaml"
    gt = yaml.safe_load(gt_path.read_text(encoding="utf-8"))
    if gt.get("split") != "development" and not args.held_out_final_run:
        print(f"Refusing to score held-out scenario '{args.scenario}' without --held-out-final-run.", file=sys.stderr)
        return 2
    run = json.loads(args.run_result.read_text(encoding="utf-8"))
    result = evaluate(run, gt)

    if result["model"].startswith("mock"):
        print("NOTE: this RunResult was produced with MOCKED model responses. Scores test the harness, "
              "not model quality.\n")
    print(f"Run {result['run_id']} ({result['model']}, status {result['run_status']}) vs '{args.scenario}'")
    for c in result["checks"]:
        print(f"  [{'PASS' if c['pass'] else 'FAIL'}] {c['check']}" + (f" - {c['detail']}" if c["detail"] else ""))
    print(f"\nChecks passed: {result['checks_passed']}/{result['checks_total']}")
    print("Citation diagnostics:", json.dumps(result["citation"], indent=2))
    print(f"Semantic grounding: {result['semantic_grounding']} ({len(result['manual_review'])} items)")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"Full evaluation written to {args.json}")
    return 0 if result["checks_passed"] == result["checks_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
