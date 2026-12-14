import io
import json
import logging
import re

from discoverylens.ingest import load_directory, load_documents
from discoverylens.logging_utils import configure_logging, log_event, stage
from discoverylens.models import Diagnostics
from discoverylens.security import scan_document
from tests.conftest import REPO_ROOT, TERAVALE_DOCS


def test_injection_in_development_scenario_is_flagged_as_diagnostic():
    docs, _ = load_directory(TERAVALE_DOCS)
    flags = [f for d in docs for f in scan_document(d)]
    assert {f.document_id for f in flags} == {next(d.id for d in docs if d.filename == "it_access_notes.md")}
    assert {f.pattern for f in flags} >= {"ignore_instructions"}


def test_benign_text_is_not_flagged():
    docs, _ = load_documents([("a.md", b"Please follow the onboarding instructions in the handbook.")])
    assert scan_document(docs[0]) == []


def test_structured_logging_emits_json_with_fields():
    buf = io.StringIO()
    configure_logging(stream=buf)
    log_event("claim_rejected", reason="QUOTE_NOT_FOUND", document_id="D01")
    record = json.loads(buf.getvalue().strip())
    assert record["event"] == "claim_rejected" and record["reason"] == "QUOTE_NOT_FOUND"


def test_stage_timer_records_duration_and_failure():
    buf = io.StringIO()
    configure_logging(stream=buf)
    diagnostics = Diagnostics()
    try:
        with stage("verify", diagnostics):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    lines = [json.loads(line) for line in buf.getvalue().splitlines()]
    assert lines[-1]["success"] is False and lines[-1]["level"] == "ERROR"
    assert diagnostics.stage_timings[0].stage == "verify"
    logging.getLogger("discoverylens").handlers.clear()


def test_application_code_never_references_ground_truth_or_scenario_specifics():
    source = "\n".join(p.read_text() for p in (REPO_ROOT / "src").rglob("*.py"))
    forbidden = ["ground_truth", "teravale", "lumen", "Supplier exception", "Handling Minutes",
                 "Bank Receipts", "Plant 1", "onboarding"]
    found = [w for w in forbidden if re.search(re.escape(w), source, re.I)]
    assert found == []
