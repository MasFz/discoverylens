from __future__ import annotations

import os
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from discoverylens.models import Metric

# Test isolation from real credentials, applied before any test module is imported:
# - the developer's .env is never loaded (DISCOVERYLENS_ENV_FILE="" disables it);
# - provider keys and selections inherited from the shell are removed;
# - both SDKs point to an unroutable local address, so even an accidental real
#   client could not reach a paid API.
os.environ["DISCOVERYLENS_ENV_FILE"] = ""
for _name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "LLM_PROVIDER", "OPENAI_MODEL",
              "DISCOVERYLENS_MODEL", "DISCOVERYLENS_EFFORT"):
    os.environ.pop(_name, None)
os.environ["OPENAI_BASE_URL"] = "http://127.0.0.1:9/v1"
os.environ["ANTHROPIC_BASE_URL"] = "http://127.0.0.1:9"

REPO_ROOT = Path(__file__).resolve().parent.parent
# Only the development scenario's documents are used by tests. The held-out
# scenario and all ground truth files are never read by application tests.
TERAVALE_DOCS = REPO_ROOT / "data" / "scenarios" / "teravale" / "documents"


def workbook_bytes(sheets: dict[str, list[list]]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


_CONTEXT = dict(measure="count", unit="items per month", period_reference="September 2026",
                scope="all sites", process="invoice handling", population="supplier invoices")


def make_metric(id: str, value: float, *, document_id: str = "D01", label: str = "REPORTED",
                precision: str = "approximate", evidence_id: str | None = None, **context) -> Metric:
    return Metric(id=id, evidence_id=evidence_id or f"E-{id}", document_id=document_id, label=label,
                  value=value, precision=precision, **{**_CONTEXT, **context})


@pytest.fixture
def metric_factory():
    return make_metric
