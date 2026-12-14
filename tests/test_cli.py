from __future__ import annotations

import json

import pytest

from discoverylens import cli
from tests.conftest import TERAVALE_DOCS
from tests.mock_teravale import teravale_llm


@pytest.mark.parametrize("provider,key_var", [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")])
def test_cli_writes_result_and_report_with_mocked_llm(monkeypatch, tmp_path, capsys, provider, key_var):
    monkeypatch.setenv(key_var, "test-placeholder")  # never sent: the LLM is mocked
    chosen = []
    monkeypatch.setattr(cli, "create_llm", lambda config: chosen.append(config.provider) or teravale_llm())
    code = cli.main(["run", str(TERAVALE_DOCS), "--rate", "50", "--out", str(tmp_path), "--provider", provider])
    assert code == 0 and chosen == [provider]
    result = json.loads((tmp_path / "run_result.json").read_text())
    assert result["status"] == "COMPLETE" and result["hourly_rate_assumption"] == 50
    assert "Run status: COMPLETE" in (tmp_path / "report.md").read_text()
    assert "COMPLETE" in capsys.readouterr().out


@pytest.mark.parametrize("provider,key_var", [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")])
def test_cli_reports_missing_credentials_without_running(monkeypatch, tmp_path, capsys, provider, key_var):
    # A key for the other provider must not be used instead: no cross-provider fallback.
    monkeypatch.setenv("ANTHROPIC_API_KEY" if provider == "openai" else "OPENAI_API_KEY", "other-provider-key")
    monkeypatch.setattr(cli, "create_llm", lambda config: pytest.fail("must not create a client"))
    code = cli.main(["run", str(TERAVALE_DOCS), "--out", str(tmp_path), "--provider", provider])
    assert code == 1
    assert not (tmp_path / "run_result.json").exists()
    err = capsys.readouterr().err
    assert "error" in err.lower() and key_var in err
