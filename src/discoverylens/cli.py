"""Minimal command-line entry point.

    discoverylens run <documents_dir> [--rate 48] [--tolerance 0.15] [--out DIR]

Writes run_result.json and report.md, prints the output paths and run status.
Settings come from the environment, then from `.env` (never overriding the
environment): LLM_PROVIDER (openai | anthropic), OPENAI_MODEL / DISCOVERYLENS_MODEL,
the provider's API key, and DISCOVERYLENS_* limits. `--provider` overrides
LLM_PROVIDER for one run.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from discoverylens.compare import DEFAULT_TOLERANCE
from discoverylens.env import load_env_file
from discoverylens.llm import (
    API_KEY_VARS,
    PROVIDER_NAMES,
    PROVIDERS,
    LLMConfig,
    LLMError,
    create_llm,
    env_api_key,
)
from discoverylens.logging_utils import configure_logging
from discoverylens.pipeline import run_directory
from discoverylens.report import render_report

EXIT_CODES = {"COMPLETE": 0, "PARTIAL": 2, "FAILED": 1}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="discoverylens")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Analyze a directory of discovery documents (.txt, .md, .xlsx).")
    run.add_argument("directory", type=Path)
    run.add_argument("--rate", type=float, default=None, help="Loaded hourly staff cost (user assumption).")
    run.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                     help="Relative tolerance for approximate values (default 0.15).")
    run.add_argument("--out", type=Path, default=None, help="Output directory (default outputs/<run_id>).")
    run.add_argument("--provider", choices=PROVIDERS, default=None,
                     help="AI provider for this run (default: LLM_PROVIDER, else openai).")
    run.add_argument("--verbose", action="store_true", help="Log stage events (JSON lines) to stderr.")
    args = parser.parse_args(argv)

    configure_logging(logging.INFO if args.verbose else logging.WARNING)
    if not args.directory.is_dir():
        print(f"Not a directory: {args.directory}", file=sys.stderr)
        return 1
    load_env_file()
    try:
        config = LLMConfig.from_env(args.provider)
        if not env_api_key(config.provider):
            print(f"Configuration error: set {API_KEY_VARS[config.provider][0]} for "
                  f"{PROVIDER_NAMES[config.provider]} (see README).", file=sys.stderr)
            return 1
        llm = create_llm(config)
    except LLMError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1
    print(f"Provider: {PROVIDER_NAMES[config.provider]} · model: {config.model}", file=sys.stderr)

    result = run_directory(args.directory, llm, user_hourly_rate=args.rate, tolerance=args.tolerance,
                           pricing=config)
    out = args.out or Path("outputs") / result.run_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "run_result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    (out / "report.md").write_text(render_report(result), encoding="utf-8")
    print(f"Run {result.run_id}: {result.status}")
    for reason in result.status_reasons:
        print(f"  - {reason}")
    print(f"Report: {out / 'report.md'}\nRunResult: {out / 'run_result.json'}")
    return EXIT_CODES[result.status]


if __name__ == "__main__":
    sys.exit(main())
