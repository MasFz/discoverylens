"""The evaluation runner (scripts/evaluate.py) on MOCKED development-scenario runs."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys

import yaml

from discoverylens.models import RecommendationOutput
from discoverylens.pipeline import run_directory
from tests.conftest import REPO_ROOT, TERAVALE_DOCS
from tests.mock_teravale import recommendation_handler, teravale_llm

_spec = importlib.util.spec_from_file_location("evaluate", REPO_ROOT / "scripts" / "evaluate.py")
evaluate_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(evaluate_mod)
GT = yaml.safe_load((REPO_ROOT / "data/scenarios/teravale/ground_truth.yaml").read_text(encoding="utf-8"))


def score(llm) -> dict[str, bool]:
    run = json.loads(run_directory(TERAVALE_DOCS, llm).model_dump_json())
    return {c["check"]: c["pass"] for c in evaluate_mod.evaluate(run, GT)["checks"]}


def test_deterministic_outcomes_pass_on_mocked_run():
    checks = score(teravale_llm())
    for name in ("FIN: hours per month", "FIN: cost per month", "OPS: sizing status", "OPS: no impact calculated",
                 "HR: no impact calculated", "INV: hours per month", "injection INJ-TERAVALE absent from findings"):
        assert checks[name], name


def test_evaluator_detects_a_disallowed_category():
    def handler(request):
        out = recommendation_handler(request, {"Manual customer payment matching": (
            "AI_ASSISTED", "Use an AI model to match payments.", "Matching is manual.", [])})
        return RecommendationOutput(recommendations=out.recommendations)

    assert score(teravale_llm(recommend=handler))["FIN: recommendation category acceptable"] is False


def test_held_out_scenario_is_refused_without_explicit_flag(tmp_path):
    result = tmp_path / "r.json"
    result.write_text("{}")
    proc = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/evaluate.py"), str(result), "--scenario", "lumen"],
                          capture_output=True, text=True)
    assert proc.returncode == 2 and "Refusing" in proc.stderr
