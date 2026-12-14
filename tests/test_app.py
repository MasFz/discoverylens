"""UI behaviour of the Streamlit app, exercised headlessly with Streamlit's AppTest.

No network calls: demo mode uses scripted responses, and live mode is tested with a
stand-in client class patched over `OpenAILLM` / `AnthropicLLM` that fails like a
rejected key. (tests/conftest.py also keeps the real .env and keys out.)
"""

from __future__ import annotations

import json

import pytest
from streamlit.testing.v1 import AppTest

import discoverylens.llm as llm_module
import discoverylens_demo
from discoverylens.llm import LLMError
from discoverylens.models import LLMCallRecord
from discoverylens.report import DEMO_BANNER, render_report
from discoverylens_demo.teravale import teravale_llm
from tests.conftest import REPO_ROOT

APP = str(REPO_ROOT / "app.py")
ANALYZE = "Analyze discovery materials"


@pytest.fixture(autouse=True)
def no_credentials(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def start() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception
    return at


def analyze_button(at: AppTest):
    return next(b for b in at.button if b.label == ANALYZE)


def texts(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [w.value for w in at.warning] + [e.value for e in at.error]
    parts += [s.value for s in at.success] + [i.value for i in at.info] + [c.value for c in at.caption]
    return "\n".join(str(p) for p in parts)


def run_demo(at: AppTest) -> AppTest:
    analyze_button(at).click().run()
    assert not at.exception
    return at


# ---------------------------------------------------------------- demo mode

def test_demo_mode_is_default_without_api_key_and_runs_without_one():
    at = start()
    assert at.sidebar.radio[0].value.startswith("Demo")
    assert not analyze_button(at).disabled
    run_demo(at)
    result = at.session_state["result"]
    assert result.mode == "demo" and result.status == "COMPLETE" and len(result.opportunities) == 4
    assert result.model.startswith("mock")


def test_demo_output_is_labeled_in_ui_and_exports():
    at = run_demo(start())
    assert DEMO_BANNER in texts(at)
    result = at.session_state["result"]
    report = render_report(result)
    assert DEMO_BANNER in report and "Execution mode: demo" in report
    assert json.loads(result.model_dump_json())["mode"] == "demo"
    labels = [b.proto.label for b in at.get("download_button")]
    assert labels == ["Download report (Markdown)", "Download data (JSON)"]


def test_demo_diagnostics_say_not_applicable_instead_of_zero_usage():
    at = run_demo(start())
    body = texts(at)
    assert "not applicable" in body.lower()
    assert "Tokens: 0" not in body and "0 input" not in body


def test_demo_overview_and_unquantified_impact_not_shown_as_zero():
    at = run_demo(start())
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Documents processed"] == "8 of 8"
    assert metrics["With quantified impact"] == "2"
    assert metrics["Conflicting or insufficient evidence"] == "2"
    body = texts(at)
    assert "Not quantified: the sources disagree" in body
    assert "Not quantified: the documents do not contain all the inputs" in body
    assert "0 staff hours" not in body


def test_reruns_and_downloads_do_not_repeat_the_analysis():
    at = run_demo(start())
    calls = len(at.session_state["result"].diagnostics.llm_calls)
    for _ in range(3):
        at.run()
    assert at.session_state["run_count"] == 1
    assert at.session_state["phase"] == "idle"
    assert len(at.session_state["result"].diagnostics.llm_calls) == calls


def test_interrupted_run_is_not_restarted_automatically():
    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["phase"] = "running"
    at.session_state["run_count"] = 0
    at.run()
    assert at.session_state["run_count"] == 0 and at.session_state["phase"] == "idle"
    assert "interrupted" in texts(at)


def test_partial_run_is_displayed_honestly(monkeypatch):
    failing = teravale_llm(model="mock-demo")
    failing.extract["it_access_notes.md"] = LLMError("SERVER", "overloaded")
    monkeypatch.setattr(discoverylens_demo, "demo_llm", lambda: failing)
    at = run_demo(start())
    assert at.session_state["result"].status == "PARTIAL"
    warning = "\n".join(w.value for w in at.warning)
    assert "Analysis incomplete" in warning and "it_access_notes.md" in warning
    assert {m.label: m.value for m in at.metric}["Documents processed"] == "7 of 8"


def test_failed_run_shows_error_and_no_opportunities(monkeypatch):
    failing = teravale_llm(model="mock-demo", consolidate=LLMError("SERVER", "down"))
    monkeypatch.setattr(discoverylens_demo, "demo_llm", lambda: failing)
    at = run_demo(start())
    assert at.session_state["result"].status == "FAILED"
    assert any("Analysis failed" in e.value for e in at.error)
    assert any("analysis failed" in i.value for i in at.info)


# ---------------------------------------------------------------- live mode

def switch_to_live(at: AppTest, provider: str | None = None) -> AppTest:
    at.sidebar.radio[0].set_value(next(o for o in at.sidebar.radio[0].options if o.startswith("Live"))).run()
    assert not at.exception
    if provider:
        provider_radio(at).set_value(provider).run()
        assert not at.exception
    return at


def provider_radio(at: AppTest):
    return next(r for r in at.sidebar.radio if r.label == "AI provider")


def test_live_mode_defaults_to_openai_and_shows_provider_and_model():
    at = switch_to_live(start())
    assert provider_radio(at).value == "openai"
    sidebar = "\n".join(m.value for m in at.sidebar.markdown)
    assert "Will use **OpenAI** · model `gpt-5.4-mini`" in sidebar
    assert any("official list prices" in c.value for c in at.sidebar.caption)
    switch_to_live(at, "anthropic")
    assert "Will use **Anthropic**" in "\n".join(m.value for m in at.sidebar.markdown)


def test_live_mode_is_default_when_the_default_provider_has_a_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-not-a-real-key")
    at = start()
    assert at.sidebar.radio[0].value.startswith("Live")
    assert any("OpenAI API key found" in m.value for m in at.sidebar.success)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_live_mode_without_key_cannot_analyze_or_use_mocks(monkeypatch, provider):
    # A key for the *other* provider must not make this one usable: no cross-provider fallback.
    other = "ANTHROPIC_API_KEY" if provider == "openai" else "OPENAI_API_KEY"
    monkeypatch.setenv(other, "placeholder-other-provider-key")
    at = switch_to_live(start(), provider)
    next(b for b in at.button if b.label == "Add sample documents").click().run()
    assert analyze_button(at).disabled
    assert any("needs an" in i.value and "API key" in i.value for i in at.info)
    assert at.session_state["run_count"] == 0 and at.session_state["result"] is None


class RejectedKeyLLM:
    """Stands in for a provider client: every call fails as an invalid key would."""

    instances: list = []

    def __init__(self, config, api_key=None):
        self.config, self.api_key, self.calls = config, api_key, []
        RejectedKeyLLM.instances.append(self)

    @property
    def model(self):
        return self.config.model

    @property
    def provider(self):
        return self.config.provider

    def complete(self, request):
        self.calls.append(LLMCallRecord(stage=request.stage, document_id=request.document_id, model=self.model,
                                        served_model=None, input_tokens=0, output_tokens=0, latency_ms=5.0,
                                        attempts=1, success=False, error_kind="AUTHENTICATION", error="invalid"))
        raise LLMError("AUTHENTICATION", "invalid api key")


@pytest.mark.parametrize("provider,cls_name,other_name", [("openai", "OpenAILLM", "AnthropicLLM"),
                                                          ("anthropic", "AnthropicLLM", "OpenAILLM")])
def test_live_failure_is_reported_and_never_falls_back(monkeypatch, provider, cls_name, other_name):
    RejectedKeyLLM.instances.clear()
    monkeypatch.setattr(llm_module, cls_name, RejectedKeyLLM)
    monkeypatch.setattr(llm_module, other_name, lambda *a, **k: pytest.fail("other provider used"))
    monkeypatch.setattr(discoverylens_demo, "demo_llm", lambda: pytest.fail("demo responses used in live mode"))
    at = switch_to_live(start(), provider)
    at.sidebar.text_input[0].input("placeholder-not-a-real-key").run()
    next(b for b in at.button if b.label == "Add sample documents").click().run()
    analyze_button(at).click().run()
    assert not at.exception
    result = at.session_state["result"]
    assert result.mode == "live" and result.status == "FAILED" and not result.opportunities
    assert result.provider == provider and not result.model.startswith("mock")
    assert RejectedKeyLLM.instances[-1].api_key == "placeholder-not-a-real-key"
    assert len(result.diagnostics.llm_calls) == 1  # stopped after the systemic error
    assert DEMO_BANNER not in texts(at)
    assert any("AUTHENTICATION" in e.value for e in at.error)
    assert "placeholder-not-a-real-key" not in result.model_dump_json() + render_report(result)
