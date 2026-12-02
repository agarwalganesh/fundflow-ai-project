"""Regression tests for PROMPT 13 — provider / model configuration.

These tests pin the current-valid model IDs and the AIGateway's
provider-fallback behavior. They guard against three regressions:

1. Stale model IDs being re-introduced (the previous
   ``llama-3.1-8b-instant``, ``anthropic/claude-3.5-sonnet``,
   ``llama-3.3-70b`` all returned "model not found" on production
   logs at the time of the fix).

2. The AIGateway failing to fall back when one provider errors.

3. The provider classes defaulting to a stale model when the
   settings model is empty.

The tests do not require any live LLM credentials — they verify
configuration shape and the fallback contract.
"""
from __future__ import annotations

from app.core.config import settings
from app.services.ai_gateway import AIGateway, _DEFAULT_PROVIDER_ORDER
from app.services.providers.base import (
    AuthError,
    ModelUnavailableError,
    NetworkError,
    Provider,
    RateLimitError,
)
from app.services.providers.cerebras_provider import CerebrasProvider
from app.services.providers.groq_provider import GroqProvider


# ── Configuration shape ────────────────────────────────────────────


# Models that production logs have proven to be invalid. If any of
# these re-appear in the configuration the test fails — this is the
# regression that produced the original 503 cascade.
STALE_MODELS = {
    "groq": "llama-3.1-8b-instant",
    "openrouter": "anthropic/claude-3.5-sonnet",
    "cerebras": "llama-3.3-70b",
}


def test_default_provider_order_matches_design() -> None:
    """The fallback chain is groq → openrouter → cerebras, by design."""
    assert _DEFAULT_PROVIDER_ORDER == (
        "groq",
        "openrouter",
        "cerebras",
    )


def test_settings_models_are_currently_valid() -> None:
    """The Settings defaults do not contain any of the known-stale
    models that caused the production 503."""
    assert settings.GROQ_MODEL not in STALE_MODELS.values()
    assert settings.OPENROUTER_MODEL not in STALE_MODELS.values()
    assert settings.CEREBRAS_MODEL not in STALE_MODELS.values()


def test_settings_models_are_non_empty() -> None:
    """Empty models would break every provider call; catch the
    regression early."""
    assert settings.GROQ_MODEL.strip()
    assert settings.OPENROUTER_MODEL.strip()
    assert settings.CEREBRAS_MODEL.strip()


def test_settings_base_urls_match_provider_documentation() -> None:
    """The OpenAI-compatible endpoint URLs must remain stable."""
    assert settings.GROQ_BASE_URL == "https://api.groq.com/openai/v1"
    assert (
        settings.OPENROUTER_BASE_URL == "https://openrouter.ai/api/v1"
    )
    assert settings.CEREBRAS_BASE_URL == "https://api.cerebras.ai/v1"


# ── Provider class default models ─────────────────────────────────


def test_groq_provider_default_model_is_current() -> None:
    assert GroqProvider.default_model != STALE_MODELS["groq"]
    assert GroqProvider.default_model.strip()


def test_openrouter_provider_resolves_via_settings() -> None:
    """The OpenRouterProvider has no class-level ``default_model``;
    it always defers to ``settings.OPENROUTER_MODEL``. The current
    settings value must not be the stale one."""
    assert settings.OPENROUTER_MODEL != STALE_MODELS["openrouter"]
    assert settings.OPENROUTER_MODEL.strip()


def test_cerebras_provider_default_model_is_current() -> None:
    assert CerebrasProvider.default_model != STALE_MODELS["cerebras"]
    assert CerebrasProvider.default_model.strip()


# ── AIGateway fallback contract ───────────────────────────────────


class _StubProvider(Provider):
    """Bare-minimum provider that records calls and returns canned
    output. Lets the AIGateway walk its real fallback path without
    making any network calls."""

    def __init__(self, name, *, raises=None, returns=None):
        self.name = name
        self.calls = []
        self._raises = raises
        self._returns = returns

    def is_configured(self) -> bool:
        return True

    def _call_provider(self, messages, model, **kwargs):
        self.calls.append({"messages": messages, "model": model})
        if self._raises is not None:
            raise self._raises
        return self._returns


def test_aigateway_calls_providers_in_designated_order() -> None:
    """Three configured providers are tried in the documented order
    when each returns successfully."""
    providers = [
        _StubProvider(name=n, returns=f"answer-from-{n}")
        for n in ("groq", "openrouter", "cerebras")
    ]
    providers_by_name = {p.name: p for p in providers}

    gw = AIGateway()
    # Force the gateway to use these stubs in the documented order.
    gw._providers = providers

    result = gw.chat(
        [{"role": "user", "content": "hi"}],
        model="test-model",
    )
    assert result == "answer-from-groq"
    # Only the first provider (groq) was called; subsequent ones
    # were short-circuited because the first succeeded.
    assert providers_by_name["groq"].calls
    assert not providers_by_name["openrouter"].calls
    assert not providers_by_name["cerebras"].calls


def test_aigateway_falls_back_when_first_provider_errors() -> None:
    """If the primary provider raises an auth failure, the gateway
    MUST try the next provider rather than giving up."""
    providers = [
        _StubProvider(name="groq", raises=AuthError("groq 401")),
        _StubProvider(name="openrouter", returns="answer-from-openrouter"),
        _StubProvider(name="cerebras", returns="answer-from-cerebras"),
    ]
    providers_by_name = {p.name: p for p in providers}

    gw = AIGateway()
    gw._providers = providers

    result = gw.chat(
        [{"role": "user", "content": "hi"}],
        model="test-model",
    )
    assert result == "answer-from-openrouter"
    assert providers_by_name["groq"].calls
    assert providers_by_name["openrouter"].calls
    assert not providers_by_name["cerebras"].calls


def test_aigateway_falls_back_on_rate_limit_and_network_errors() -> None:
    """Rate-limit and network errors are recoverable; the gateway
    MUST try the next provider."""
    providers = [
        _StubProvider(name="groq", raises=RateLimitError("groq 429")),
        _StubProvider(name="openrouter", raises=NetworkError("openrouter timeout")),
        _StubProvider(name="cerebras", returns="answer-from-cerebras"),
    ]
    providers_by_name = {p.name: p for p in providers}

    gw = AIGateway()
    gw._providers = providers

    result = gw.chat(
        [{"role": "user", "content": "hi"}],
        model="test-model",
    )
    assert result == "answer-from-cerebras"
    assert providers_by_name["groq"].calls
    assert providers_by_name["openrouter"].calls
    assert providers_by_name["cerebras"].calls


def test_aigateway_returns_none_when_all_providers_fail() -> None:
    """If every configured provider raises, the gateway returns
    None so the caller (e.g. cover-letter route) can surface a 503
    instead of crashing."""
    providers = [
        _StubProvider(name="groq", raises=AuthError("groq 401")),
        _StubProvider(name="openrouter", raises=ModelUnavailableError("openrouter 404")),
        _StubProvider(name="cerebras", raises=NetworkError("cerebras down")),
    ]

    gw = AIGateway()
    gw._providers = providers

    result = gw.chat(
        [{"role": "user", "content": "hi"}],
        model="test-model",
    )
    assert result is None


def test_aigateway_skips_unconfigured_providers() -> None:
    """A provider with no API key (is_configured() == False) must be
    skipped, not called."""
    providers = [
        _StubProvider(name="groq", returns="should-not-be-called"),
        _StubProvider(name="openrouter", returns="answer-from-openrouter"),
        _StubProvider(name="cerebras", returns="answer-from-cerebras"),
    ]
    providers[0].is_configured = lambda: False  # type: ignore[assignment]

    gw = AIGateway()
    gw._providers = providers

    result = gw.chat(
        [{"role": "user", "content": "hi"}],
        model="test-model",
    )
    assert result == "answer-from-openrouter"
    assert not providers[0].calls


def test_aigateway_handles_unconfigured_everywhere() -> None:
    """When no provider is configured the gateway returns None
    cleanly without raising."""
    providers = [
        _StubProvider(name="groq", returns="should-not-be-called"),
        _StubProvider(name="openrouter", returns="should-not-be-called"),
        _StubProvider(name="cerebras", returns="should-not-be-called"),
    ]
    for p in providers:
        p.is_configured = lambda: False  # type: ignore[assignment]

    gw = AIGateway()
    gw._providers = providers

    assert (
        gw.chat(
            [{"role": "user", "content": "hi"}],
            model="test-model",
        )
        is None
    )
    for p in providers:
        assert not p.calls


# ── structured_output fallback contract ────────────────────────────


def test_structured_output_falls_back_when_first_provider_fails() -> None:
    """Structured output (used by resume parsing) must fall back too,
    returning None when every provider fails."""
    providers = [
        _StubProvider(name="groq", raises=AuthError("groq 401")),
        _StubProvider(name="openrouter", raises=NetworkError("openrouter timeout")),
        _StubProvider(name="cerebras", returns='{"name":"Alex"}'),
    ]
    gw = AIGateway()
    gw._providers = providers

    result = gw.structured_output(
        "extract this",
        schema={"type": "object", "properties": {"name": {"type": "string"}}},
    )
    assert result == {"name": "Alex"}


def test_structured_output_returns_none_when_all_providers_fail() -> None:
    """When structured output fails on every provider, the gateway
    returns None (the resume service detects this and falls back to
    regex extraction)."""
    providers = [
        _StubProvider(name="groq", raises=AuthError("groq 401")),
        _StubProvider(name="openrouter", raises=NetworkError("openrouter timeout")),
        _StubProvider(name="cerebras", raises=ModelUnavailableError("cerebras 404")),
    ]
    gw = AIGateway()
    gw._providers = providers

    result = gw.structured_output(
        "extract this",
        schema={"type": "object", "properties": {"name": {"type": "string"}}},
    )
    assert result is None


def test_provider_chat_passes_model_through_to_call() -> None:
    """The model id passed to AIGateway.chat() must reach the
    underlying provider's _call_provider. Regression: a previous
    refactor accidentally dropped the model arg, which would silently
    send the wrong model to the provider."""
    providers = [_StubProvider(name="groq", returns="ok")]

    gw = AIGateway()
    gw._providers = providers

    gw.chat(
        [{"role": "user", "content": "hi"}],
        model="the-correct-model-id",
    )
    assert providers[0].calls[0]["model"] == "the-correct-model-id"
