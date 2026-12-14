"""OpenAILLM behaviour against a fake Responses client (no network).

Responses are real `openai.types.responses.Response` objects built from dicts,
so the adapter is exercised against the SDK's own types, not loose stand-ins.
"""

from __future__ import annotations

import io
import json
import logging

import httpx2 as httpx  # transport used by openai>=3 (test-only import)
import openai
import pytest
from openai.types.responses import Response

from discoverylens.ingest import load_documents
from discoverylens.llm import (
    KNOWN_PRICES,
    AnthropicLLM,
    LLMConfig,
    LLMError,
    LLMRequest,
    OpenAILLM,
    create_llm,
    estimate_cost,
    known_price,
    strict_json_schema,
)
from discoverylens.logging_utils import configure_logging
from discoverylens.models import ExtractionOutput, LLMCallRecord
from discoverylens.pipeline import run_pipeline
from discoverylens_demo import sample_files
from discoverylens_demo.teravale import teravale_llm

REQUEST = httpx.Request("POST", "https://api.openai.com/v1/responses")
GOOD = json.dumps({"claims": [{"kind": "PAIN", "claim": "c", "quote": "some quoted text", "fact_id": None,
                               "metric": None}]})


def status_error(cls, code: int, headers: dict | None = None):
    return cls("error", response=httpx.Response(code, request=REQUEST, headers=headers or {}), body=None)


def response(text: str | None = GOOD, *, status: str = "completed", reason: str | None = None,
             refusal: str | None = None, usage: dict | None = None) -> Response:
    content = []
    if text is not None:
        content.append({"type": "output_text", "text": text, "annotations": []})
    if refusal is not None:
        content.append({"type": "refusal", "refusal": refusal})
    output = [{"type": "reasoning", "id": "rs_1", "summary": []}]
    if content:
        output.append({"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                       "content": content})
    return Response.model_validate(dict(
        id="resp_1", object="response", created_at=0, model="gpt-5.4-mini-2026-03-17", status=status,
        output=output, parallel_tool_calls=False, tool_choice="auto", tools=[], error=None,
        incomplete_details={"reason": reason} if reason else None,
        usage=usage or {"input_tokens": 1200, "input_tokens_details": {"cached_tokens": 200, "cache_write_tokens": 0},
                        "output_tokens": 400, "output_tokens_details": {"reasoning_tokens": 150},
                        "total_tokens": 1600},
    ))


class FakeResponses:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.params: list[dict] = []

    def create(self, **params):
        self.params.append(params)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeClient:
    def __init__(self, *outcomes):
        self.responses = FakeResponses(*outcomes)


def make(*outcomes, **config):
    sleeps: list[float] = []
    client = FakeClient(*outcomes)
    cfg = LLMConfig(model="gpt-5.4-mini", provider="openai", **config)
    return OpenAILLM(config=cfg, sleep=sleeps.append, client=client), client.responses, sleeps


def req():
    return LLMRequest(stage="extract", system="sys", user="secret document body", output_type=ExtractionOutput,
                      document_id="D01")


# ---------------------------------------------------------------- request and success

def test_valid_structured_output_is_parsed_and_request_is_strict_and_tool_free():
    llm, api, _ = make(response())
    out = llm.complete(req())
    assert out.claims[0].quote == "some quoted text"
    params = api.params[0]
    fmt = params["text"]["format"]
    assert fmt == {"type": "json_schema", "name": "ExtractionOutput", "strict": True,
                   "schema": strict_json_schema(ExtractionOutput)}  # the same schema the Anthropic adapter sends
    assert params["instructions"] == "sys" and params["input"] == [{"role": "user", "content": "secret document body"}]
    assert params["store"] is False and params["max_output_tokens"] == 16000
    assert "tools" not in params and "reasoning" not in params  # no tools; model-default reasoning effort


def test_effort_is_sent_as_reasoning_effort():
    llm, api, _ = make(response(), effort="low")
    llm.complete(req())
    assert api.params[0]["reasoning"] == {"effort": "low"}


def test_token_usage_reasoning_cached_and_served_model_are_recorded():
    llm, _, _ = make(response())
    llm.complete(req())
    call = llm.calls[0]
    assert (call.input_tokens, call.output_tokens, call.reasoning_tokens, call.cached_input_tokens) == (1200, 400, 150, 200)
    assert call.served_model == "gpt-5.4-mini-2026-03-17" and call.model == "gpt-5.4-mini"
    assert call.success and call.attempts == 1 and call.latency_ms >= 0 and call.stop_reason == "completed"


# ---------------------------------------------------------------- bad responses

@pytest.mark.parametrize("resp,kind", [
    (response(text=None, refusal="I can't help with that."), "REFUSAL"),
    (response(text='{"claims": [', status="incomplete", reason="max_output_tokens"), "TRUNCATED"),
    (response(text=None, status="incomplete", reason="max_output_tokens"), "TRUNCATED"),  # all budget spent reasoning
    (response(text=None, status="incomplete", reason="content_filter"), "REFUSAL"),
    (response(text="not json"), "MALFORMED"),
    (response(text=json.dumps({"claims": [{"kind": "WRONG", "claim": "x"}]})), "MALFORMED"),
    (response(text=json.dumps({"claims": [], "extra": 1})), "MALFORMED"),
    (response(text=""), "MALFORMED"),
])
def test_bad_responses_raise_typed_errors_without_retry_and_keep_usage(resp, kind):
    llm, api, sleeps = make(resp)
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == kind and len(api.params) == 1 and sleeps == []
    call = llm.calls[0]
    assert call.error_kind == kind and not call.success
    assert call.input_tokens == 1200 and call.output_tokens == 400  # paid tokens are still counted


def test_truncation_records_the_incomplete_reason():
    llm, _, _ = make(response(text=None, status="incomplete", reason="max_output_tokens"))
    with pytest.raises(LLMError):
        llm.complete(req())
    assert llm.calls[0].stop_reason == "incomplete:max_output_tokens"


# ---------------------------------------------------------------- transport errors and retries

def test_rate_limit_is_retried_honouring_retry_after():
    llm, api, sleeps = make(status_error(openai.RateLimitError, 429, {"retry-after": "3"}), response())
    llm.complete(req())
    assert len(api.params) == 2 and llm.calls[0].attempts == 2 and sleeps == [3.0]


def test_rate_limit_exhaustion_is_reported_as_rate_limit():
    llm, api, sleeps = make(*[status_error(openai.RateLimitError, 429)] * 3, max_attempts=3)
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == "RATE_LIMIT" and len(api.params) == 3 and len(sleeps) == 2


def test_timeout_is_retried_then_reported_as_timeout():
    llm, api, _ = make(*[openai.APITimeoutError(request=REQUEST)] * 2, max_attempts=2)
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == "TIMEOUT" and len(api.params) == 2


def test_server_error_then_success():
    llm, _, _ = make(status_error(openai.InternalServerError, 503), response())
    assert llm.complete(req()).claims


@pytest.mark.parametrize("exc,kind", [
    (status_error(openai.AuthenticationError, 401), "AUTHENTICATION"),
    (status_error(openai.PermissionDeniedError, 403), "PERMISSION"),
    (status_error(openai.NotFoundError, 404), "NOT_FOUND"),
    (status_error(openai.BadRequestError, 400), "BAD_REQUEST"),
])
def test_non_transient_errors_are_not_retried(exc, kind):
    llm, api, sleeps = make(exc, response())
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == kind and len(api.params) == 1 and sleeps == []


def test_sdk_retries_and_timeout_are_configured_on_the_real_client():
    llm = OpenAILLM(config=LLMConfig(model="gpt-5.4-mini", provider="openai", timeout_s=42.0),
                    api_key="placeholder-key")
    assert llm.client.max_retries == 0  # retries happen only in our loop, each one counted
    assert llm.client.timeout == 42.0
    assert "placeholder-key" not in repr(llm)


def test_missing_key_is_an_authentication_error_raised_locally():
    with pytest.raises(LLMError) as err:
        OpenAILLM(config=LLMConfig(model="gpt-5.4-mini", provider="openai"))
    assert err.value.kind == "AUTHENTICATION"


def test_logs_never_contain_prompt_document_or_key():
    stream = io.StringIO()
    configure_logging(logging.INFO, stream)
    llm, _, _ = make(status_error(openai.RateLimitError, 429), response())
    llm.api_key = "placeholder-secret-key"
    llm.complete(req())
    logs = stream.getvalue()
    assert "llm_call" in logs and "llm_retry" in logs and '"provider": "openai"' in logs
    assert "secret document body" not in logs and "some quoted text" not in logs and "placeholder-secret" not in logs


# ---------------------------------------------------------------- cost

def call(input_tokens, output_tokens, reasoning=None, cached=None):
    return LLMCallRecord(stage="extract", document_id=None, model="gpt-5.4-mini", served_model=None,
                         input_tokens=input_tokens, output_tokens=output_tokens, reasoning_tokens=reasoning,
                         cached_input_tokens=cached, latency_ms=1, attempts=1, success=True)


def test_cost_counts_reasoning_once_and_prices_cached_input(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    config = LLMConfig.from_env()
    assert (config.price_input_per_mtok, config.price_cached_input_per_mtok, config.price_output_per_mtok) == \
        KNOWN_PRICES["gpt-5.4-mini"] == (0.75, 0.075, 4.50)
    cost, note = estimate_cost([call(1_000_000, 1_000_000, reasoning=600_000, cached=200_000)], config)
    # 800k uncached x 0.75 + 200k cached x 0.075 + 1M output (reasoning already inside) x 4.50
    assert cost == pytest.approx(0.6 + 0.015 + 4.5)
    assert "official list prices" in note and "counted once" in note


def test_configured_prices_override_official_ones(monkeypatch):
    monkeypatch.setenv("DISCOVERYLENS_PRICE_INPUT_PER_MTOK", "1")
    monkeypatch.setenv("DISCOVERYLENS_PRICE_OUTPUT_PER_MTOK", "2")
    config = LLMConfig.from_env("openai")
    assert (config.price_input_per_mtok, config.price_output_per_mtok) == (1.0, 2.0)
    assert config.price_cached_input_per_mtok is None  # cached tokens then priced as normal input
    cost, _ = estimate_cost([call(1_000_000, 1_000_000, cached=500_000)], config)
    assert cost == pytest.approx(3.0)


def test_unknown_model_has_unknown_cost(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "some-future-model")
    cost, note = estimate_cost([call(10, 10)], LLMConfig.from_env("openai"))
    assert cost is None and note.startswith("Unknown")


def test_known_price_matches_dated_snapshots_only():
    assert known_price("gpt-5.4-mini-2026-03-17") == KNOWN_PRICES["gpt-5.4-mini"]
    assert known_price("gpt-5.4-mini-pro") is None and known_price("gpt-5.4") is None


# ---------------------------------------------------------------- provider selection and configuration

def test_openai_is_the_default_provider_with_its_default_model():
    config = LLMConfig.from_env()
    assert (config.provider, config.model) == ("openai", "gpt-5.4-mini")


def test_provider_and_models_come_from_their_own_variables(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5.4")
    monkeypatch.setenv("DISCOVERYLENS_MODEL", "claude-x")
    assert (LLMConfig.from_env().provider, LLMConfig.from_env().model) == ("anthropic", "claude-x")
    assert LLMConfig.from_env("openai").model == "gpt-5.4"  # explicit choice overrides LLM_PROVIDER
    assert LLMConfig.from_env().price_input_per_mtok is None  # no built-in Anthropic prices


@pytest.mark.parametrize("env,value", [("LLM_PROVIDER", "gemini"), ("DISCOVERYLENS_EFFORT", "turbo")])
def test_invalid_configuration_is_rejected(monkeypatch, env, value):
    monkeypatch.setenv(env, value)
    with pytest.raises(LLMError) as err:
        LLMConfig.from_env()
    assert err.value.kind == "CONFIGURATION"


def test_effort_values_are_validated_per_provider(monkeypatch):
    monkeypatch.setenv("DISCOVERYLENS_EFFORT", "none")  # valid for OpenAI, not for Anthropic
    assert LLMConfig.from_env("openai").effort == "none"
    with pytest.raises(LLMError):
        LLMConfig.from_env("anthropic")


def test_create_llm_returns_the_selected_provider_only():
    openai_llm = create_llm(LLMConfig(model="gpt-5.4-mini", provider="openai"), api_key="placeholder")
    anthropic_llm = create_llm(LLMConfig(model="claude-x", provider="anthropic"), api_key="placeholder")
    assert type(openai_llm) is OpenAILLM and openai_llm.provider == "openai"
    assert type(anthropic_llm) is AnthropicLLM and anthropic_llm.provider == "anthropic"


# ---------------------------------------------------------------- pipeline compatibility

class ScriptedResponsesClient:
    """Serves the demo fixture's answers through the OpenAI response shape, so the real
    OpenAILLM request-building, parsing and validation run inside the full pipeline."""

    def __init__(self):
        self.scripted = teravale_llm(model="fixture")
        self.responses = self
        self.params: list[dict] = []

    def create(self, **params):
        self.params.append(params)
        system, user = params["instructions"], params["input"][0]["content"]
        stage = {"ExtractionOutput": "extract", "ConsolidationOutput": "consolidate",
                 "RecommendationOutput": "recommend"}[params["text"]["format"]["name"]]
        from discoverylens.models import ConsolidationOutput, RecommendationOutput

        output_type = {"extract": ExtractionOutput, "consolidate": ConsolidationOutput,
                       "recommend": RecommendationOutput}[stage]
        result = self.scripted.complete(LLMRequest(stage=stage, system=system, user=user, output_type=output_type))
        return response(text=result.model_dump_json())


def test_pipeline_runs_unchanged_through_the_openai_adapter():
    client = ScriptedResponsesClient()
    llm = OpenAILLM(config=LLMConfig.from_env("openai"), client=client, sleep=lambda s: None)
    documents, issues = load_documents(sample_files())
    result = run_pipeline(documents, llm, load_issues=issues)
    assert result.status == "COMPLETE" and len(result.opportunities) == 4
    assert result.provider == "openai" and result.model == "gpt-5.4-mini" and result.mode == "live"
    assert all(c.reasoning_tokens == 150 for c in result.diagnostics.llm_calls)
    assert result.diagnostics.estimated_cost_usd is not None and "official list prices" in result.diagnostics.cost_note
    assert all(p["store"] is False for p in client.params)
