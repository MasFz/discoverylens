"""AnthropicLLM behaviour against a fake SDK client (no network)."""

from __future__ import annotations

import io
import json
import logging
from types import SimpleNamespace

import anthropic
import httpx2 as httpx  # transport used by anthropic>=2 (test-only import)
import pytest

from discoverylens.llm import AnthropicLLM, LLMConfig, LLMError, LLMRequest, estimate_cost, strict_json_schema
from discoverylens.logging_utils import configure_logging
from discoverylens.models import ConsolidationOutput, ExtractionOutput, LLMCallRecord

REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
GOOD = json.dumps({"claims": [{"kind": "PAIN", "claim": "c", "quote": "some quoted text", "fact_id": None,
                               "metric": None}]})


def status_error(cls, code: int, headers: dict | None = None):
    response = httpx.Response(code, request=REQUEST, headers=headers or {})
    return cls("error", response=response, body=None)


def response(text: str = GOOD, stop_reason: str = "end_turn", **extra):
    return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
                           stop_reason=stop_reason, model="served-model",
                           usage=SimpleNamespace(input_tokens=120, output_tokens=40), **extra)


class FakeClient:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.params: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.params.append(params)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make(*outcomes, **config):
    sleeps: list[float] = []
    client = FakeClient(*outcomes)
    llm = AnthropicLLM(config=LLMConfig(model="test-model", **config), sleep=sleeps.append, client=client)
    return llm, client, sleeps


def req():
    return LLMRequest(stage="extract", system="sys", user="secret document body", output_type=ExtractionOutput,
                      document_id="D01")


def test_success_records_tokens_latency_and_sends_schema():
    llm, client, _ = make(response())
    out = llm.complete(req())
    assert out.claims[0].quote == "some quoted text"
    call = llm.calls[0]
    assert (call.success, call.attempts, call.input_tokens, call.output_tokens) == (True, 1, 120, 40)
    assert call.served_model == "served-model" and call.latency_ms >= 0
    params = client.params[0]
    assert params["model"] == "test-model"
    assert params["output_config"]["format"]["type"] == "json_schema"
    assert params["betas"] and params["fallbacks"] == "default"


def test_refusal_fallback_can_be_disabled():
    llm, client, _ = make(response(), refusal_fallback=False)
    llm.complete(req())
    assert "betas" not in client.params[0] and "fallbacks" not in client.params[0]


def test_transient_errors_are_retried_with_bounded_attempts():
    llm, client, sleeps = make(status_error(anthropic.RateLimitError, 429, {"retry-after": "2"}),
                               anthropic.APITimeoutError(request=REQUEST), response(), max_attempts=3)
    llm.complete(req())
    assert len(client.params) == 3 and llm.calls[0].attempts == 3
    assert sleeps[0] == 2.0 and len(sleeps) == 2


def test_retries_stop_at_max_attempts():
    llm, client, _ = make(*[status_error(anthropic.InternalServerError, 500)] * 5, max_attempts=2)
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == "SERVER" and len(client.params) == 2
    assert llm.calls[0].success is False and llm.calls[0].attempts == 2


@pytest.mark.parametrize("exc,kind", [
    (status_error(anthropic.AuthenticationError, 401), "AUTHENTICATION"),
    (status_error(anthropic.BadRequestError, 400), "BAD_REQUEST"),
    (status_error(anthropic.NotFoundError, 404), "NOT_FOUND"),
])
def test_non_transient_errors_are_not_retried(exc, kind):
    llm, client, sleeps = make(exc, response())
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == kind and len(client.params) == 1 and sleeps == []


def test_missing_credentials_are_classified_as_authentication():
    llm, _, _ = make(TypeError("Could not resolve authentication method. Expected one of api_key"))
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == "AUTHENTICATION"


def test_timeout_exhaustion_is_reported_as_timeout():
    llm, _, _ = make(*[anthropic.APITimeoutError(request=REQUEST)] * 3)
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == "TIMEOUT"


@pytest.mark.parametrize("resp,kind", [
    (response(stop_reason="refusal", stop_details=SimpleNamespace(category="cyber")), "REFUSAL"),
    (response(stop_reason="max_tokens"), "TRUNCATED"),
    (response(text="not json"), "MALFORMED"),
    (response(text=json.dumps({"claims": [{"kind": "WRONG", "claim": "x"}]})), "MALFORMED"),
    (response(text=json.dumps({"claims": [], "extra": 1})), "MALFORMED"),
    (response(text=""), "MALFORMED"),
])
def test_bad_responses_raise_typed_errors_without_retry(resp, kind):
    llm, client, _ = make(resp)
    with pytest.raises(LLMError) as err:
        llm.complete(req())
    assert err.value.kind == kind and len(client.params) == 1
    assert llm.calls[0].error_kind == kind


def test_logs_never_contain_prompt_or_document_content():
    stream = io.StringIO()
    configure_logging(logging.INFO, stream)
    llm, _, _ = make(status_error(anthropic.RateLimitError, 429), response())
    llm.complete(req())
    logs = stream.getvalue()
    assert "llm_call" in logs and "llm_retry" in logs
    assert "secret document body" not in logs and "some quoted text" not in logs


def test_strict_schema_closes_objects_and_requires_all_properties():
    schema = strict_json_schema(ConsolidationOutput)

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                yield node
            for v in node.values():
                yield from objects(v)
        elif isinstance(node, list):
            for v in node:
                yield from objects(v)

    found = list(objects(schema))
    assert found
    for obj in found:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    assert '"default"' not in json.dumps(schema)


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("DISCOVERYLENS_MODEL", "some-model")
    monkeypatch.setenv("DISCOVERYLENS_MAX_ATTEMPTS", "5")
    monkeypatch.setenv("DISCOVERYLENS_EFFORT", "high")
    monkeypatch.setenv("DISCOVERYLENS_REFUSAL_FALLBACK", "0")
    config = LLMConfig.from_env()
    assert (config.model, config.max_attempts, config.effort, config.refusal_fallback) == ("some-model", 5, "high", False)
    monkeypatch.setenv("DISCOVERYLENS_EFFORT", "turbo")
    with pytest.raises(LLMError) as err:
        LLMConfig.from_env()
    assert err.value.kind == "CONFIGURATION"


def test_cost_is_unknown_without_pricing_and_computed_with_it():
    calls = [LLMCallRecord(stage="extract", document_id=None, model="m", served_model="m", input_tokens=1_000_000,
                           output_tokens=500_000, latency_ms=1, attempts=1, success=True)]
    cost, note = estimate_cost(calls, LLMConfig())
    assert cost is None and note.startswith("Unknown")
    cost, _ = estimate_cost(calls, LLMConfig(price_input_per_mtok=2.0, price_output_per_mtok=10.0))
    assert cost == pytest.approx(7.0)
