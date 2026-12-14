"""Minimal structured-output LLM clients.

`StructuredLLM` is the only interface pipeline stages depend on, so tests inject
a fake. Two thin adapters implement it:

- `AnthropicLLM`: Messages API with JSON outputs (`output_config.format`).
- `OpenAILLM`: Responses API with Structured Outputs (`text.format`, strict
  JSON schema), `store=False`, no tools.

Both send the same strict JSON schema derived from the Pydantic output model
and validate the response with the same Pydantic code (`parse_output`), so the
pipeline sees identical behaviour whichever provider answered.

Retries live in exactly one place: each SDK's own retry loop is disabled
(`max_retries=0`) and `_RetryingLLM.complete` retries transient failures (rate
limits, timeouts, connection and 5xx errors) with bounded exponential backoff,
so each attempt is counted. Non-transient failures (authentication, bad
request, refusal, truncation, malformed output) are not retried.

Prompts, document contents and API keys are never logged.
"""

from __future__ import annotations

import copy
import json
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from discoverylens.logging_utils import log_event
from discoverylens.models import LLMCallRecord, LLMErrorKind

T = TypeVar("T", bound=BaseModel)

Provider = Literal["anthropic", "openai"]
PROVIDERS: tuple[Provider, ...] = ("openai", "anthropic")
PROVIDER_NAMES = {"openai": "OpenAI", "anthropic": "Anthropic"}
DEFAULT_PROVIDER: Provider = "openai"  # initial evaluation provider (see README)
DEFAULT_MODEL = "claude-opus-5-5"  # Anthropic default; overridable; availability is verified at first real call
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"
API_KEY_VARS: dict[Provider, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    "openai": ("OPENAI_API_KEY",),
}
EFFORTS: dict[Provider, set[str]] = {
    "anthropic": {"low", "medium", "high", "xhigh", "max"},
    # Union of OpenAI reasoning-effort values; each model accepts a subset
    # (gpt-5.4-mini: none, low, medium, high, xhigh). The API rejects the rest.
    "openai": {"none", "minimal", "low", "medium", "high", "xhigh", "max"},
}

# Official list prices in USD per 1M tokens: (input, cached input, output).
# Source: https://developers.openai.com/api/docs/models/gpt-5.4-mini (checked 2026-12-07).
# Standard processing only; regional-processing endpoints cost 10% more.
KNOWN_PRICES: dict[str, tuple[float, float, float]] = {
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
}


class LLMError(Exception):
    def __init__(self, kind: LLMErrorKind, message: str):
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class LLMRequest:
    stage: str
    system: str
    user: str
    output_type: type[BaseModel]
    document_id: str | None = None


class StructuredLLM(Protocol):
    model: str
    calls: list[LLMCallRecord]

    def complete(self, request: LLMRequest) -> BaseModel: ...


# ---------------------------------------------------------------- configuration

def _env_float(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise LLMError("CONFIGURATION", f"{name} must be a number") from exc


def env_api_key(provider: Provider) -> str | None:
    """The provider's API key from the environment, if any. Callers must never display or log it."""
    for name in API_KEY_VARS[provider]:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def known_price(model: str) -> tuple[float, float, float] | None:
    """Official prices for a model id or one of its dated snapshots (e.g. gpt-5.4-mini-2026-03-17)."""
    for name, prices in KNOWN_PRICES.items():
        if model == name or (model.startswith(name + "-") and model[len(name) + 1:][:1].isdigit()):
            return prices
    return None


@dataclass(frozen=True)
class LLMConfig:
    model: str = DEFAULT_MODEL
    provider: Provider = "anthropic"
    max_tokens: int = 16000
    timeout_s: float = 180.0
    max_attempts: int = 3
    effort: str | None = None              # None = model default
    refusal_fallback: bool = True          # Anthropic only: server-side fallback on refusal (beta)
    price_input_per_mtok: float | None = None
    price_output_per_mtok: float | None = None
    price_cached_input_per_mtok: float | None = None  # None: cached tokens priced as normal input
    price_source: str | None = None

    @classmethod
    def from_env(cls, provider: str | None = None) -> LLMConfig:
        provider = (provider or os.environ.get("LLM_PROVIDER", "").strip().lower() or DEFAULT_PROVIDER)
        if provider not in PROVIDERS:
            raise LLMError("CONFIGURATION", f"Unsupported LLM_PROVIDER: {provider} (use openai or anthropic)")
        effort = os.environ.get("DISCOVERYLENS_EFFORT", "").strip() or None
        if effort and effort not in EFFORTS[provider]:
            raise LLMError("CONFIGURATION", f"Unsupported DISCOVERYLENS_EFFORT for {provider}: {effort}")
        if provider == "openai":
            model = os.environ.get("OPENAI_MODEL", "").strip() or DEFAULT_OPENAI_MODEL
        else:
            model = os.environ.get("DISCOVERYLENS_MODEL", "").strip() or DEFAULT_MODEL
        price_in = _env_float("DISCOVERYLENS_PRICE_INPUT_PER_MTOK")
        price_out = _env_float("DISCOVERYLENS_PRICE_OUTPUT_PER_MTOK")
        price_cached = _env_float("DISCOVERYLENS_PRICE_CACHED_INPUT_PER_MTOK")
        source = "configured per-token prices" if price_in is not None and price_out is not None else None
        official = known_price(model) if provider == "openai" else None
        if source is None and official:
            price_in, price_cached, price_out = official
            source = f"official list prices for {model} (standard processing, checked 2026-12-07)"
        return cls(
            model=model,
            provider=provider,
            max_tokens=int(_env_float("DISCOVERYLENS_MAX_TOKENS") or 16000),
            timeout_s=_env_float("DISCOVERYLENS_TIMEOUT_S") or 180.0,
            max_attempts=max(1, int(_env_float("DISCOVERYLENS_MAX_ATTEMPTS") or 3)),
            effort=effort,
            refusal_fallback=os.environ.get("DISCOVERYLENS_REFUSAL_FALLBACK", "1").strip() not in {"0", "false"},
            price_input_per_mtok=price_in,
            price_output_per_mtok=price_out,
            price_cached_input_per_mtok=price_cached,
            price_source=source,
        )


def estimate_cost(calls: list[LLMCallRecord], config: LLMConfig) -> tuple[float | None, str]:
    """Cost from recorded usage. Reasoning tokens are already part of output tokens and are not added again."""
    if config.price_input_per_mtok is None or config.price_output_per_mtok is None:
        return None, "Unknown: model pricing is not configured (set DISCOVERYLENS_PRICE_*_PER_MTOK)."
    cached = sum(c.cached_input_tokens or 0 for c in calls)
    uncached = sum(c.input_tokens for c in calls) - cached
    cached_price = (config.price_cached_input_per_mtok if config.price_cached_input_per_mtok is not None
                    else config.price_input_per_mtok)
    tokens_out = sum(c.output_tokens for c in calls)
    cost = (uncached / 1e6 * config.price_input_per_mtok + cached / 1e6 * cached_price
            + tokens_out / 1e6 * config.price_output_per_mtok)
    note = f"Estimate from {config.price_source or 'configured per-token prices'}"
    note += "; reasoning tokens are billed as output and counted once"
    if config.provider == "anthropic":
        note += "; excludes any fallback-model repricing"
    return cost, note + "."


# ---------------------------------------------------------------- schema

def strict_json_schema(model: type[BaseModel]) -> dict:
    """JSON schema for structured outputs: every object closed and every property required.

    Optional fields stay nullable (anyOf with null) but must be present, and
    defaults are removed, so the model always emits the full shape.
    """
    schema = copy.deepcopy(model.model_json_schema())

    def fix(node):
        if isinstance(node, list):
            for item in node:
                fix(item)
            return
        if not isinstance(node, dict):
            return
        node.pop("default", None)
        if node.get("type") == "object" and "properties" in node:
            node["additionalProperties"] = False
            node["required"] = list(node["properties"])
        for key, value in node.items():
            if key in ("properties", "$defs"):
                for sub in value.values():
                    fix(sub)
            else:
                fix(value)

    fix(schema)
    return schema


def parse_output(text: str, output_type: type[T]) -> T:
    try:
        return output_type.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise LLMError("MALFORMED", f"Response did not match {output_type.__name__}: {str(exc)[:300]}") from exc


# ---------------------------------------------------------------- shared client logic

TRANSIENT: set[LLMErrorKind] = {"RATE_LIMIT", "TIMEOUT", "CONNECTION", "SERVER"}
# Errors that will repeat on every call (credentials, access, unknown model, configuration).
SYSTEMIC: set[LLMErrorKind] = {"AUTHENTICATION", "PERMISSION", "NOT_FOUND", "CONFIGURATION"}


def _classify(exc: Exception, sdk) -> tuple[LLMErrorKind, float | None]:
    """Map an SDK exception to an error kind. Both SDKs expose the same exception class names."""
    if isinstance(exc, TypeError) and "authentication" in str(exc).lower():
        return "AUTHENTICATION", None  # Anthropic SDK raises this locally when no credentials are configured
    retry_after = None
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            retry_after = float(response.headers.get("retry-after"))
        except (TypeError, ValueError):
            retry_after = None
    if isinstance(exc, sdk.AuthenticationError):
        return "AUTHENTICATION", None
    if isinstance(exc, sdk.PermissionDeniedError):
        return "PERMISSION", None
    if isinstance(exc, sdk.NotFoundError):
        return "NOT_FOUND", None
    if isinstance(exc, sdk.RateLimitError):
        return "RATE_LIMIT", retry_after
    if isinstance(exc, sdk.BadRequestError):
        return "BAD_REQUEST", None
    if isinstance(exc, sdk.APITimeoutError):  # subclass of APIConnectionError: check first
        return "TIMEOUT", None
    if isinstance(exc, sdk.APIConnectionError):
        return "CONNECTION", None
    if isinstance(exc, sdk.APIStatusError):
        return ("SERVER", retry_after) if exc.status_code >= 500 else ("OTHER", None)
    return "OTHER", None


@dataclass
class _Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None
    served_model: str | None = None
    stop_reason: str | None = None


@dataclass
class _RetryingLLM:
    """Retry loop, call records and output validation shared by the provider adapters.

    Subclasses implement `_make_client`, `_params`, `_send`, `_usage` and `_text`.
    """

    config: LLMConfig = field(default_factory=LLMConfig.from_env)
    sleep: Callable[[float], None] = time.sleep
    calls: list[LLMCallRecord] = field(default_factory=list)
    client: object | None = None  # injectable for tests
    # Optional explicit key (e.g. typed into the UI for one session). Never logged or stored;
    # excluded from repr. When None, the SDK resolves credentials from the environment.
    api_key: str | None = field(default=None, repr=False)

    sdk_name = ""

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = self._make_client()

    @property
    def model(self) -> str:
        return self.config.model

    @property
    def provider(self) -> str:
        return self.config.provider

    def complete(self, request: LLMRequest) -> BaseModel:
        import importlib

        sdk = importlib.import_module(self.sdk_name)
        params = self._params(request)
        start = time.perf_counter()
        attempts, usage = 0, _Usage()
        try:
            while True:
                attempts += 1
                try:
                    response = self._send(params)
                    break
                except Exception as exc:  # classified below; never swallowed
                    kind, retry_after = _classify(exc, sdk)
                    if kind not in TRANSIENT or attempts >= self.config.max_attempts:
                        raise LLMError(kind, f"{type(exc).__name__}: {str(exc)[:300]}") from exc
                    delay = retry_after if retry_after is not None else min(30.0, 2 ** (attempts - 1)) + random.random()
                    log_event("llm_retry", stage=request.stage, document_id=request.document_id,
                              attempt=attempts, error_kind=kind, delay_s=round(delay, 2))
                    self.sleep(delay)
            usage = self._usage(response)
            text = self._text(response, usage)  # raises LLMError on refusal or truncation
            if not text.strip():
                raise LLMError("MALFORMED", f"No text content in response (stop_reason={usage.stop_reason}).")
            result = parse_output(text, request.output_type)
            self._record(request, start, attempts, usage, None)
            return result
        except LLMError as exc:
            self._record(request, start, attempts, usage, exc)
            raise

    def _record(self, request: LLMRequest, start: float, attempts: int, usage: _Usage,
                error: LLMError | None) -> None:
        record = LLMCallRecord(
            stage=request.stage, document_id=request.document_id, model=self.config.model,
            served_model=usage.served_model, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            reasoning_tokens=usage.reasoning_tokens, cached_input_tokens=usage.cached_input_tokens,
            latency_ms=(time.perf_counter() - start) * 1000, attempts=attempts, success=error is None,
            stop_reason=usage.stop_reason, error_kind=error.kind if error else None,
            error=error.message if error else None,
        )
        self.calls.append(record)
        log_event("llm_call", stage=record.stage, document_id=record.document_id, provider=self.config.provider,
                  model=record.model, served_model=record.served_model, input_tokens=record.input_tokens,
                  output_tokens=record.output_tokens, reasoning_tokens=record.reasoning_tokens,
                  latency_ms=round(record.latency_ms, 1), attempts=record.attempts, success=record.success,
                  error_kind=record.error_kind)

    # Provider-specific hooks
    def _make_client(self):  # pragma: no cover - abstract
        raise NotImplementedError

    def _params(self, request: LLMRequest) -> dict:  # pragma: no cover - abstract
        raise NotImplementedError

    def _send(self, params: dict):  # pragma: no cover - abstract
        raise NotImplementedError

    def _usage(self, response) -> _Usage:  # pragma: no cover - abstract
        raise NotImplementedError

    def _text(self, response, usage: _Usage) -> str:  # pragma: no cover - abstract
        raise NotImplementedError


# ---------------------------------------------------------------- Anthropic

@dataclass
class AnthropicLLM(_RetryingLLM):
    sdk_name = "anthropic"

    def _make_client(self):
        import anthropic

        try:
            # Credentials resolve from ANTHROPIC_API_KEY (or other SDK-supported sources).
            extra = {"api_key": self.api_key} if self.api_key else {}
            return anthropic.Anthropic(timeout=self.config.timeout_s, max_retries=0, **extra)
        except anthropic.AnthropicError as exc:
            raise LLMError("CONFIGURATION", f"Could not create the Anthropic client: {exc}") from exc

    def _params(self, request: LLMRequest) -> dict:
        params = dict(
            model=self.config.model,
            max_tokens=self.config.max_tokens,
            system=request.system,
            messages=[{"role": "user", "content": request.user}],
            output_config={"format": {"type": "json_schema", "schema": strict_json_schema(request.output_type)}},
        )
        if self.config.effort:
            params["output_config"]["effort"] = self.config.effort
        if self.config.refusal_fallback:
            params["betas"] = [REFUSAL_FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _send(self, params: dict):
        return self.client.beta.messages.create(**params)

    def _usage(self, response) -> _Usage:
        usage = getattr(response, "usage", None)
        return _Usage(input_tokens=getattr(usage, "input_tokens", 0) or 0,
                      output_tokens=getattr(usage, "output_tokens", 0) or 0,
                      served_model=getattr(response, "model", None),
                      stop_reason=getattr(response, "stop_reason", None))

    def _text(self, response, usage: _Usage) -> str:
        if usage.stop_reason == "refusal":
            category = getattr(getattr(response, "stop_details", None), "category", None)
            raise LLMError("REFUSAL", f"The model declined the request (category: {category}).")
        if usage.stop_reason == "max_tokens":
            raise LLMError("TRUNCATED", "The response hit max_tokens before completing.")
        return "".join(b.text for b in response.content if getattr(b, "type", None) == "text")


# ---------------------------------------------------------------- OpenAI

@dataclass
class OpenAILLM(_RetryingLLM):
    """OpenAI Responses API with Structured Outputs.

    Uses `responses.create` with an explicit strict `json_schema` text format
    rather than `responses.parse(text_format=...)`, so that the schema and the
    Pydantic validation are exactly the ones the Anthropic adapter uses, and so
    token usage is recorded even when the output fails validation.
    """

    sdk_name = "openai"

    def _make_client(self):
        import openai

        try:
            # Credentials resolve from OPENAI_API_KEY unless a key was given explicitly.
            extra = {"api_key": self.api_key} if self.api_key else {}
            return openai.OpenAI(timeout=self.config.timeout_s, max_retries=0, **extra)
        except openai.OpenAIError as exc:
            # Raised locally when no key is configured; the message never contains a key.
            raise LLMError("AUTHENTICATION", "No OpenAI API key is configured (set OPENAI_API_KEY).") from exc

    def _params(self, request: LLMRequest) -> dict:
        params = dict(
            model=self.config.model,
            instructions=request.system,
            input=[{"role": "user", "content": request.user}],
            max_output_tokens=self.config.max_tokens,
            text={"format": {"type": "json_schema", "name": request.output_type.__name__,
                             "schema": strict_json_schema(request.output_type), "strict": True}},
            store=False,  # do not keep responses on OpenAI's side; nothing here needs them later
        )
        if self.config.effort:
            params["reasoning"] = {"effort": self.config.effort}
        return params

    def _send(self, params: dict):
        return self.client.responses.create(**params)

    def _usage(self, response) -> _Usage:
        usage = getattr(response, "usage", None)
        out_details = getattr(usage, "output_tokens_details", None)
        in_details = getattr(usage, "input_tokens_details", None)
        incomplete = getattr(response, "incomplete_details", None)
        status = getattr(response, "status", None)
        reason = getattr(incomplete, "reason", None)
        return _Usage(input_tokens=getattr(usage, "input_tokens", 0) or 0,
                      output_tokens=getattr(usage, "output_tokens", 0) or 0,
                      reasoning_tokens=getattr(out_details, "reasoning_tokens", None),
                      cached_input_tokens=getattr(in_details, "cached_tokens", None),
                      served_model=getattr(response, "model", None),
                      stop_reason=f"{status}:{reason}" if reason else status)

    def _text(self, response, usage: _Usage) -> str:
        parts = [part for item in (getattr(response, "output", None) or [])
                 if getattr(item, "type", None) == "message" for part in (getattr(item, "content", None) or [])]
        refusals = [getattr(p, "refusal", "") for p in parts if getattr(p, "type", None) == "refusal"]
        if refusals:
            raise LLMError("REFUSAL", f"The model declined the request: {refusals[0][:200]}")
        status = getattr(response, "status", None)
        if status == "incomplete":
            reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            if reason == "content_filter":
                raise LLMError("REFUSAL", "The response was stopped by the provider's content filter.")
            raise LLMError("TRUNCATED", f"The response is incomplete (reason: {reason}); "
                                        "max_output_tokens may be too low.")
        if status not in (None, "completed"):
            error = getattr(response, "error", None)
            raise LLMError("OTHER", f"Response status {status}: {getattr(error, 'message', '')}"[:300])
        return "".join(getattr(p, "text", "") for p in parts if getattr(p, "type", None) == "output_text")


def create_llm(config: LLMConfig, api_key: str | None = None) -> StructuredLLM:
    """The live client for the configured provider. Never falls back to another provider or to mocks."""
    if config.provider == "openai":
        return OpenAILLM(config=config, api_key=api_key)
    return AnthropicLLM(config=config, api_key=api_key)
