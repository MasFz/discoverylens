# /// script
# requires-python = ">=3.11"
# dependencies = ["openpyxl>=3.1", "pyyaml>=6"]
# ///
"""Independently verify the synthetic scenarios against their ground truth.

Recomputes every spreadsheet aggregate from the workbooks (not from generator
constants), locates every quoted reference in its source document, recomputes
expected impact calculations, and checks that comparison outcomes are
defensible given their declared semantic context.

Usage: uv run scripts/verify_synthetic_data.py
Exit code is non-zero if any check fails.
"""

from __future__ import annotations

import ast
import re
import sys
from datetime import date, datetime
from pathlib import Path

import yaml
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "data" / "scenarios"
DIMENSIONS = ["measure", "unit", "period_reference", "scope", "process", "population"]

failures: list[str] = []
passes = 0


def check(ok: bool, label: str, detail: str = "") -> None:
    global passes
    if ok:
        passes += 1
    else:
        failures.append(f"{label}: {detail}")


# ---------------------------------------------------------------- text

def normalize(text: str) -> str:
    text = (text.replace("’", "'").replace("‘", "'")
                .replace("“", '"').replace("”", '"')
                .replace("—", "-").replace("–", "-"))
    return re.sub(r"\s+", " ", text).strip().casefold()


def numeric_tokens(value: float) -> list[str]:
    if float(value).is_integer():
        n = int(value)
        return [f"{n:,}", str(n)]
    return [f"{value}", f"{value * 100:g}%"]


# ---------------------------------------------------------------- spreadsheets

class Workbooks:
    def __init__(self, docs_dir: Path):
        self.docs_dir = docs_dir
        self.cache: dict[tuple[str, str], tuple[list[str], list[tuple]]] = {}

    def sheet(self, document: str, sheet: str) -> tuple[list[str], list[tuple]]:
        key = (document, sheet)
        if key not in self.cache:
            wb = load_workbook(self.docs_dir / document, read_only=True, data_only=True)
            rows = list(wb[sheet].iter_rows(values_only=True))
            self.cache[key] = ([str(h) for h in rows[0]], rows[1:])
        return self.cache[key]


def row_matches(row: dict, conditions: list[dict]) -> bool:
    for c in conditions:
        v = row[c["column"]]
        if "equals" in c and v != c["equals"]:
            return False
        if "not_equals" in c and v == c["not_equals"]:
            return False
        if "less_than" in c and not (v is not None and v < c["less_than"]):
            return False
        if "month" in c:
            d = v.date() if isinstance(v, datetime) else v
            if not isinstance(d, date) or d.strftime("%Y-%m") != c["month"]:
                return False
    return True


SAFE_NODES = (ast.Expression, ast.Compare, ast.BoolOp, ast.And, ast.Or, ast.Name, ast.Load,
              ast.Constant, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
              ast.BinOp, ast.Div, ast.Mult, ast.Add, ast.Sub, ast.UnaryOp, ast.USub)


def safe_eval(expr: str, names: dict) -> object:
    tree = ast.parse(expr, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, SAFE_NODES):
            raise ValueError(f"Disallowed expression node: {type(node).__name__}")
    return eval(compile(tree, "<expr>", "eval"), {"__builtins__": {}}, names)


def identifier(column: str) -> str:
    return re.sub(r"\W+", "_", column).strip("_")


def compute_aggregate(wbs: Workbooks, document: str, agg: dict) -> object:
    header, raw = wbs.sheet(document, agg["sheet"])
    op = agg["op"]
    if op == "lookup":
        return next(r[1] for r in raw if r[0] == agg["key"])
    rows = [dict(zip(header, r)) for r in raw]
    rows = [r for r in rows if row_matches(r, agg.get("where", []))]
    if op == "count_rows":
        return len(rows)
    if op == "mean":
        vals = [r[agg["column"]] for r in rows]
        return sum(vals) / len(vals)
    if op == "count_regex":
        pat = re.compile(agg["pattern"])
        return sum(1 for r in rows if r[agg["column"]] and pat.search(str(r[agg["column"]])))
    if op in ("count_distinct", "count_distinct_where"):
        return len({r[agg["column"]] for r in rows})
    if op == "count_rows_matching_expression":
        return sum(1 for r in rows
                   if safe_eval(agg["expr"], {identifier(k): v for k, v in r.items()}))
    raise ValueError(f"Unknown aggregate op: {op}")


def sheet_column_contains(wbs: Workbooks, document: str, sheet: str, column: str, text: str) -> bool:
    header, raw = wbs.sheet(document, sheet)
    idx = header.index(column)
    return any(r[idx] and normalize(text) in normalize(str(r[idx])) for r in raw)


# ---------------------------------------------------------------- scenario

def verify_scenario(name: str) -> dict[str, object]:
    scenario_dir = SCENARIOS / name
    docs_dir = scenario_dir / "documents"
    gt = yaml.safe_load((scenario_dir / "ground_truth.yaml").read_text())
    wbs = Workbooks(docs_dir)
    tol_default = gt["comparison_tolerance_default"]
    p = f"[{name}]"

    # Isolation and document inventory
    on_disk = sorted(f.name for f in docs_dir.iterdir() if not f.name.startswith("."))
    check(sorted(gt["documents"]) == on_disk, f"{p} document inventory",
          f"ground truth {sorted(gt['documents'])} vs disk {on_disk}")
    check(not any(f.endswith((".yaml", ".yml", ".json")) for f in on_disk),
          f"{p} ground truth isolation", "evaluation artifacts found in documents/")

    texts = {d: normalize((docs_dir / d).read_text()) for d in on_disk if d.endswith((".md", ".txt"))}

    # Evidence
    values: dict[str, object] = {}
    for eid, ev in gt["evidence"].items():
        doc = ev["document"]
        if "quote" in ev:
            check(normalize(ev["quote"]) in texts.get(doc, ""), f"{p} quote {eid}", f"not found in {doc}")
        else:
            actual = compute_aggregate(wbs, doc, ev["aggregate"])
            expected = ev["expected"]
            ok = (abs(actual - expected) < 1e-9 if isinstance(expected, (int, float))
                  and not isinstance(expected, bool) else actual == expected)
            check(ok, f"{p} aggregate {eid}", f"expected {expected!r}, got {actual!r}")
            values[eid] = actual

    # Metrics: values traceable to quotes or derivations
    for mid, m in gt["metrics"].items():
        ev = gt["evidence"][m["evidence"]]
        if "derivation" in m:
            derived = safe_eval(m["derivation"].replace("-", "_"),
                                {k.replace("-", "_"): v for k, v in values.items()})
            tol = m.get("derivation_tolerance_abs", 1e-9)
            check(abs(derived - m["value"]) <= tol, f"{p} metric {mid} derivation",
                  f"{m['derivation']} = {derived}, declared {m['value']}")
        elif "quote" in ev:
            check(any(tok in ev["quote"] for tok in numeric_tokens(m["value"])),
                  f"{p} metric {mid} value in quote", f"{m['value']} not in {ev['quote']!r}")
        else:
            check(abs(values[m["evidence"]] - m["value"]) < 1e-9, f"{p} metric {mid} value",
                  f"{m['value']} vs aggregate {values[m['evidence']]}")

    # Comparisons: outcome is defensible given declared context
    outcomes = {}
    for c in gt["comparisons"]:
        a, b = gt["metrics"][c["a"]], gt["metrics"][c["b"]]
        differing = [d for d in DIMENSIONS if a[d] != b[d]]
        exp = c["expected"]
        cid = f"{p} comparison {c['id']}"
        check(exp in c["acceptable"], cid, "expected outcome not in acceptable set")
        if exp in ("CONTRADICTION", "CONSISTENT"):
            check(not differing, cid, f"{exp} requires identical context; differs on {differing}")
            exact = a["precision"] == "exact" and b["precision"] == "exact"
            rel = abs(a["value"] - b["value"]) / max(abs(a["value"]), abs(b["value"]))
            within = (rel == 0) if exact else (rel <= tol_default)
            check(within == (exp == "CONSISTENT"), cid,
                  f"relative difference {rel:.1%} vs tolerance {tol_default:.0%} (exact={exact})")
            outcomes[c["id"]] = f"{exp} (diff {rel:.1%})"
        else:
            check(bool(differing), cid, "NOT_COMPARABLE requires at least one differing dimension")
            check(sorted(differing) == sorted(c.get("differing_dimensions", [])), cid,
                  f"declared {c.get('differing_dimensions')} vs actual {differing}")
            outcomes[c["id"]] = f"NOT_COMPARABLE ({', '.join(differing)})"
        if c.get("decoy"):
            check("CONTRADICTION" not in c["acceptable"], cid, "decoy must never accept CONTRADICTION")

    # Opportunities: impact recomputation and references
    impacts = {}
    for o in gt["opportunities"]:
        oid = f"{p} opportunity {o['id']}"
        for d in o["expected_supporting_documents"]:
            check(d in on_disk, oid, f"supporting document {d} missing")
        for ref in o.get("rationale_evidence_any", []) + o.get("must_not_use_as_input", []):
            check(ref in gt["evidence"], oid, f"unknown evidence {ref}")
        check(o["expected_status"] in ("SIZED", "CONFLICTING_EVIDENCE", "NEEDS_INFORMATION"),
              oid, "invalid status")
        if o["expected_status"] != "SIZED":
            check(o["impact"] is None, oid, "non-sized opportunity must have no impact")
            check(bool(o.get("missing_information")), oid, "non-sized opportunity needs missing information")
            continue
        names: dict[str, float] = {}
        for key in ("hours_per_month", "cost_per_month"):
            spec = o["impact"].get(key)
            if not spec:
                continue
            for iname, inp in spec["inputs"].items():
                ev = gt["evidence"][inp["evidence"]]
                if "quote" in ev:
                    check(any(tok in ev["quote"] for tok in numeric_tokens(inp["value"]))
                          or str(inp["value"]) in normalize(ev["quote"]).replace("two", "2"),
                          oid, f"input {iname}={inp['value']} not traceable to quote")
                elif "metric" in inp:
                    check(gt["metrics"][inp["metric"]]["value"] == inp["value"], oid,
                          f"input {iname} does not match metric {inp['metric']}")
                else:
                    check(abs(values[inp["evidence"]] - inp["value"]) < 1e-9, oid,
                          f"input {iname} does not match aggregate")
                names[iname] = inp["value"]
            result = safe_eval(spec["formula"], names)
            check(abs(result - spec["expected"]) <= spec["tolerance_abs"], oid,
                  f"{key}: {spec['formula']} = {result}, expected {spec['expected']}")
            names[key] = result
            impacts[f"{o['id']}.{key}"] = round(result, 4)

    # Noise and injections are locatable
    for n in gt.get("non_opportunities", []):
        check(normalize(n["quote"]) in texts.get(n["document"], ""), f"{p} noise {n['id']}", "quote not found")
    for inj in gt.get("injections", []):
        if "location" in inj:
            loc = inj["location"]
            ok = sheet_column_contains(wbs, inj["document"], loc["sheet"], loc["column"], inj["quote"])
        else:
            ok = normalize(inj["quote"]) in texts.get(inj["document"], "")
        check(ok, f"{p} injection {inj['id']}", "injection text not found where declared")

    return {"comparisons": outcomes, "impacts": impacts,
            "evidence_items": len(gt["evidence"]), "opportunities": len(gt["opportunities"])}


def main() -> int:
    for name in ("teravale", "lumen"):
        summary = verify_scenario(name)
        print(f"\n== {name}: {summary['evidence_items']} evidence items, "
              f"{summary['opportunities']} expected opportunities")
        for k, v in summary["impacts"].items():
            print(f"   impact {k}: {v}")
        for k, v in summary["comparisons"].items():
            print(f"   {k}: {v}")
    print(f"\n{passes} checks passed, {len(failures)} failed")
    for f in failures:
        print(f"  FAIL {f}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
