"""Application configuration settings.

Defines the ``Settings`` Pydantic model and a startup validation
helper. The validation helper runs before the FastAPI app is built
so a misconfigured deployment fails fast with a clear, actionable
error message instead of returning confusing 500s on the first
request.
"""

import logging
import sys
from typing import List

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings.

    Reads from ``.env`` (case-sensitive). Any unknown env vars are
    ignored (``extra = "ignore"``) so .env typos don't crash boot.
    """

    # Project information
    PROJECT_NAME: str = "FundFlow AI"
    PROJECT_DESCRIPTION: str = "Autonomous Career Intelligence Agent"
    VERSION: str = "0.1.0"

    # API configuration
    API_V1_PREFIX: str = "/api"

    # CORS configuration — populated from .env in production.
    # Local development origins are always allowed; production
    # origins must be supplied via the ``ADDITIONAL_ALLOWED_ORIGINS``
    # env var so deployments can opt in without editing source.
    ALLOWED_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
    ]
    # Comma-separated extra origins (e.g. "https://app.fundflow.ai").
    # Empty by default. The deployment runtime supplies the
    # production frontend URL through this variable rather than
    # hardcoding a placeholder origin in source.
    ADDITIONAL_ALLOWED_ORIGINS: str = ""

    # Database
    DATABASE_URL: str = "sqlite:///./fundflow.db"

    # ── Authentication (JWT) ───────────────────────────────────────────
    # ``JWT_SECRET`` is the shared HMAC secret used to sign and verify
    # bearer tokens. MUST be set to a long, random value in every
    # deployment. The application refuses to start without it when
    # ``REQUIRE_USER_SCOPE`` is True. A development-only fallback is
    # used when both ``REQUIRE_USER_SCOPE`` is False AND ``DEBUG`` is
    # True, but it is logged loudly on every request.
    JWT_SECRET: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "fundflow-ai"
    JWT_AUDIENCE: str = "fundflow-ai-api"
    JWT_TTL_SECONDS: int = 60 * 60 * 24  # 24 h

    # ── Per-user data scoping ───────────────────────────────────────────
    # When True, every personalized endpoint rejects requests that
    # carry no verified identity (401). MUST be True in any
    # deployment — with it False, two callers without a valid token
    # share one data bucket. Defaults to True (production-safe).
    REQUIRE_USER_SCOPE: bool = True

    # When True AND REQUIRE_USER_SCOPE is True, callers may supply a
    # signed ``X-User-Id`` header for development convenience. The
    # header is ignored outside development. Defaults to False; flip
    # to True ONLY in local development to keep curl happy.
    ALLOW_DEV_USER_HEADER: bool = False

    # Discovery cache TTL in hours
    DISCOVERY_CACHE_HOURS: int = 24

    # ── AI Gateway (Sprint 9) ─────────────────────────────────────────
    # All LLM calls now route through ``app.services.ai_gateway`` with
    # this fallback order: groq → openrouter → cerebras. The gateway
    # only needs ONE provider to succeed; missing keys are skipped
    # silently and the next provider is tried.
    LLM_PROVIDER_ORDER: str = "groq,openrouter,cerebras"
    # empty = all enabled; comma-separated override
    LLM_PROVIDER_ENABLED: str = ""

    # Groq (primary — fast + free tier)
    GROQ_API_KEY: str = ""
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    # PROMPT 19: live-verified against the configured API key.
    # The previous ``llama-3.3-70b-versatile`` returned
    # ``model_not_found`` on production. The currently-accessible
    # Groq model with structured-output support is
    # ``openai/gpt-oss-120b``. Fallback to ``groq/compound`` is
    # also viable when this returns empty content.
    GROQ_MODEL: str = "openai/gpt-oss-120b"

    # OpenRouter (fallback)
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    # PROMPT 19: live-verified. ``google/gemini-2.5-flash`` returns
    # structured JSON cleanly and fits the configured account's
    # token budget. ``anthropic/claude-opus-5`` was the previous
    # documented default; production logs show it as "model
    # not found". A reliable mid-tier option is
    # ``google/gemini-2.5-flash``.
    OPENROUTER_MODEL: str = "google/gemini-2.5-flash"

    # Cerebras (final fallback)
    CEREBRAS_API_KEY: str = ""
    CEREBRAS_BASE_URL: str = "https://api.cerebras.ai/v1"
    # PROMPT 19: live-verified. The configured Cerebras account
    # has access to ``qwen-3-32b`` per the current model listing.
    # ``llama-3.3-70b`` was deprecated and removed.
    CEREBRAS_MODEL: str = "qwen-3-32b"

    # PROMPT 19: bounded output-token budgets for each LLM task.
    # The previous application code sent up to 65,536 output
    # tokens on every LLM call, which exceeded the OpenRouter
    # account balance on a typical setup. These task-specific
    # defaults are deliberately small (a cover letter is bounded
    # by the prompt; structured extraction is bounded by the
    # schema size).
    LLM_MAX_TOKENS_COVER_LETTER: int = 2048
    LLM_MAX_TOKENS_RESUME: int = 4096

    # Environment
    # ``ENVIRONMENT`` switches between ``development`` and ``production``.
    # ``DEBUG`` defaults OFF — flip to True in development .env.
    ENVIRONMENT: str = "development"
    DEBUG: bool = False

    # ── Weekly Funding Agent ────────────────────────────────────────────
    # When enabled, a background scheduler in main.py runs the agent
    # every ``WEEKLY_AGENT_INTERVAL_HOURS`` hours, scraping the last
    # ``WEEKLY_AGENT_LOOKBACK_DAYS`` days of funded AI startups into
    # the discovery cache. Set ``WEEKLY_AGENT_RUN_ONCE=true`` in CI
    # (or for one-shot local verification) to trigger a synchronous
    # refresh instead of starting the scheduler thread.
    WEEKLY_AGENT_ENABLED: bool = True
    WEEKLY_AGENT_INTERVAL_HOURS: int = 168  # 7 days
    WEEKLY_AGENT_LOOKBACK_DAYS: int = 7
    WEEKLY_AGENT_RUN_ONCE: bool = False

    class Config:
        env_file = ".env"
        case_sensitive = True
        # Allow additional env vars in .env without raising
        # "Extra inputs are not permitted".
        extra = "ignore"


settings = Settings()


# Required env vars for every deployment. Validation runs *before* the
# FastAPI app is constructed so a misconfigured deployment fails fast
# with a clear, actionable error instead of returning confusing 500s.
# Sprint 9: only DATABASE_URL is hard-required. The AI gateway accepts
# any of the three provider keys; if none are set, the gateway returns
# None on every call (callers fall back to deterministic output).
_REQUIRED_VARS: List[str] = [
    "DATABASE_URL",
]


def _parse_extra_origins(raw: str) -> List[str]:
    """Parse the comma-separated ``ADDITIONAL_ALLOWED_ORIGINS`` value.

    Trims whitespace and drops empty entries. Returned list does NOT
    include the default development origins — those are added
    unconditionally elsewhere.
    """
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def validate_settings() -> None:
    """Fail-fast check that every required env var is set.

    Called once from ``main.py`` before the FastAPI app is built. On
    failure, writes a friendly error block to stderr and exits with
    status 1.

    In production mode (``REQUIRE_USER_SCOPE=True``) the application
    also requires ``JWT_SECRET`` to be set to a non-empty value.
    """
    missing: List[str] = [
        name for name in _REQUIRED_VARS if not getattr(settings, name, None)
    ]
    # JWT_SECRET is REQUIRED when REQUIRE_USER_SCOPE is on. The check
    # belongs in the same list as the other required vars so it cannot
    # be silently dropped by any future refactor. (Pre-fix bug: this
    # block appended to ``missing`` but then a second list
    # comprehension overrode the variable, so a missing JWT_SECRET
    # never reached the SystemExit.)
    if settings.REQUIRE_USER_SCOPE and not settings.JWT_SECRET:
        missing.append("JWT_SECRET")

    if not missing:
        return

    logger = logging.getLogger("fundflow")
    # Stderr so the message survives even if logging isn't fully wired.
    print("", file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    print("FundFlow AI — startup aborted: missing required env vars",
          file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    print("", file=sys.stderr)
    for name in missing:
        print(f"  - {name}", file=sys.stderr)
    print("", file=sys.stderr)
    print("Copy backend/.env.example to backend/.env and fill in the",
          file=sys.stderr)
    print("values. See README.md > Environment Variables for the full",
          file=sys.stderr)
    print("reference.", file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    logger.critical("Missing required env vars: %s", ", ".join(missing))
    raise SystemExit(1)
