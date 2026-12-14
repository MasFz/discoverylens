"""Demo mode: the synthetic sample documents plus scripted (MOCKED) model responses.

Demo mode exercises the real deterministic harness (ingestion, profiling,
citation verification, quarantine, comparison, sizing, quality gate, report)
while the three model calls are answered by hand-written fixtures. No model is
called and no ground-truth file is read. Demo results say nothing about how a
real model performs.

This package lives outside the application package on purpose: application
code under `src/` stays free of scenario-specific content.
"""

from __future__ import annotations

from pathlib import Path

from discoverylens.report import DEMO_BANNER
from discoverylens_demo.scripted import ScriptedLLM

SAMPLE_NAME = "Teravale Manufacturing (synthetic)"
SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "scenarios" / "teravale" / "documents"
DEMO_MODEL_NAME = "mock-demo (no model called)"
DEMO_NOTICE = DEMO_BANNER


def sample_files() -> list[tuple[str, bytes]]:
    """The sample documents as (filename, bytes), in the same order as the pipeline's directory loader."""
    paths = sorted(p for p in SAMPLE_DIR.iterdir() if p.is_file() and not p.name.startswith("."))
    return [(p.name, p.read_bytes()) for p in paths]


def demo_llm() -> ScriptedLLM:
    """A scripted LLM answering only for the sample documents. Unknown documents get no claims."""
    from discoverylens_demo.teravale import teravale_llm

    return teravale_llm(model=DEMO_MODEL_NAME)
