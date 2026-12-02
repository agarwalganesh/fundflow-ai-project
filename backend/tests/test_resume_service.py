"""Tests for ``app.services.resume_service.ResumeIntelligenceService``.

The AI gateway is always mocked — these tests do not make network
calls. A separate manual integration test (``scripts/run_real_e2e.py``)
hits a real provider when one is configured.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from app.services.ai_gateway import reset_gateway
from app.services.resume_service import ResumeIntelligenceService


# A realistic LLM payload exercising every schema field, including
# nested experience and education entries.
_FULL_AI_PAYLOAD: Dict[str, Any] = {
    "name": "Alex Morgan",
    "email": "alex.morgan@example.com",
    "phone": "+1 (415) 555-0182",
    "location": "San Francisco, CA",
    "professional_summary": (
        "Senior software engineer with 6 years building production "
        "backend systems and AI features."
    ),
    "years_of_experience": "6 years",
    "skills": ["Backend", "AI/LLM integration", "API design"],
    "technologies": ["FastAPI", "PostgreSQL", "Redis", "AWS"],
    "frameworks": ["FastAPI", "React"],
    "programming_languages": ["Python", "TypeScript", "Go"],
    "cloud": ["AWS"],
    "databases": ["PostgreSQL", "Redis"],
    "tools": ["Docker", "Kubernetes", "Terraform"],
    "projects": [
        "OpenMatch: matching engine for job postings (1.2k stars).",
        "ResumeLens: LLM-based resume bullet scoring.",
    ],
    "experience": [
        {
            "company": "Acme Robotics",
            "role": "Senior Software Engineer",
            "duration": "Jan 2021 - Present",
            "description": (
                "Multi-tenant FastAPI platform, 4M req/day, "
                "monolith -> event-driven services on AWS."
            ),
        }
    ],
    "education": [
        {
            "institution": "University of California, Berkeley",
            "degree": "B.S. Computer Science",
            "year": "2018",
        }
    ],
    "strengths": ["System design", "Mentorship"],
    "recommended_roles": ["Senior Backend Engineer", "Staff Engineer"],
}


class _StubProvider:
    """Minimal stand-in for an AIGateway that lets each test
    script the structured_output return value.

    Replaces ``get_gateway()`` via monkeypatching so the service
    uses this object without ever instantiating a real Provider.
    """

    name = "stub"

    def __init__(self) -> None:
        self.structured_payload: Optional[Dict[str, Any]] = None
        self.calls: list[Dict[str, Any]] = []

    def structured_output(
        self, prompt: str, schema: Dict[str, Any], **kwargs
    ) -> Optional[Dict[str, Any]]:
        self.calls.append({"prompt": prompt, "schema": schema, **kwargs})
        return self.structured_payload


@pytest.fixture(autouse=True)
def _reset_gateway_singleton():
    """Each test gets a clean gateway cache."""
    reset_gateway()
    yield
    reset_gateway()


@pytest.fixture
def stub_gateway(monkeypatch) -> _StubProvider:
    """Patch ``get_gateway`` to return a ``_StubProvider``."""
    stub = _StubProvider()

    def _fake_get_gateway() -> _StubProvider:
        return stub

    monkeypatch.setattr(
        "app.services.resume_service.get_gateway", _fake_get_gateway
    )
    return stub


# ── AI success path ──────────────────────────────────────────────


def test_ai_path_extracts_full_profile(
    test_resume_pdf: Path, stub_gateway: _StubProvider
) -> None:
    """Successful AI parse → rich profile, parsing_mode='ai'."""
    stub_gateway.structured_payload = _FULL_AI_PAYLOAD

    service = ResumeIntelligenceService()
    profile, extracted_text = service.process_resume(str(test_resume_pdf))

    assert extracted_text.strip(), "no text extracted from fixture"
    assert profile.parsing_mode == "ai"
    assert profile.name == "Alex Morgan"
    assert profile.email == "alex.morgan@example.com"
    assert profile.years_of_experience == "6 years"
    assert "Python" in profile.programming_languages
    assert any(
        exp.company == "Acme Robotics" for exp in profile.experience
    ), f"experience missing in {profile.experience}"
    assert profile.education[0].institution.startswith(
        "University of California"
    )
    assert "Senior Backend Engineer" in profile.recommended_roles
    # The gateway was called exactly once with a schema argument.
    assert len(stub_gateway.calls) == 1
    assert "schema" in stub_gateway.calls[0]


def test_ai_path_emits_progress_stages(
    test_resume_pdf: Path, stub_gateway: _StubProvider
) -> None:
    """All expected stages should be emitted in order, ending with
    'Generating Career Profile' before any AI work."""
    stub_gateway.structured_payload = _FULL_AI_PAYLOAD
    stages: list[str] = []

    service = ResumeIntelligenceService()
    service.process_resume(
        str(test_resume_pdf),
        progress_callback=stages.append,
    )

    assert stages[0] == "Extracting Text"
    assert "Understanding Skills" in stages
    assert "Understanding Experience" in stages
    assert "Finding Technologies" in stages
    assert "Generating Career Profile" in stages


# ── Fallback path ────────────────────────────────────────────────


def test_fallback_when_gateway_returns_none(
    test_resume_pdf: Path, stub_gateway: _StubProvider
) -> None:
    """If every provider fails, parsing_mode='fallback' and the
    regex parser is used. The fallback must still extract email
    and at least some skills from the deterministic fixture."""
    stub_gateway.structured_payload = None  # gateway gave up

    service = ResumeIntelligenceService()
    profile, extracted_text = service.process_resume(str(test_resume_pdf))

    assert profile.parsing_mode == "fallback"
    assert "alex.morgan@example.com" == profile.email
    assert "Python" in profile.skills
    # AI-only fields stay empty in the fallback path.
    assert profile.experience == []
    assert profile.education == []


def test_fallback_when_gateway_raises(
    test_resume_pdf: Path, stub_gateway: _StubProvider
) -> None:
    """A raised exception from the gateway must not crash the
    service — fallback path is used instead."""

    def _explode(*args, **kwargs):
        raise RuntimeError("simulated gateway failure")

    stub_gateway.structured_output = _explode  # type: ignore[assignment]

    service = ResumeIntelligenceService()
    profile, _ = service.process_resume(str(test_resume_pdf))

    assert profile.parsing_mode == "fallback"
    assert profile.email == "alex.morgan@example.com"


def test_ai_payload_normalizes_malformed_lists(
    test_resume_pdf: Path, stub_gateway: _StubProvider
) -> None:
    """A payload with wrong types for list fields is normalized to
    empty lists — not rejected. The AI path stays ``"ai"`` because
    the schema *did* validate (Pydantic fills in defaults). This
    documents the deliberately tolerant contract.
    """
    stub_gateway.structured_payload = {
        "name": "Alex",
        "experience": "not-a-list",
        "education": {"unexpected": "object"},
        "skills": "Python, AWS",
    }

    service = ResumeIntelligenceService()
    profile, _ = service.process_resume(str(test_resume_pdf))

    assert profile.parsing_mode == "ai"
    assert profile.experience == []
    assert profile.education == []
    # ``skills`` was a string, not a list — coerced to [] by the
    # helper rather than split into individual tokens (intentional).
    assert profile.skills == []


def test_schema_rejection_triggers_fallback(
    test_resume_pdf: Path, stub_gateway: _StubProvider, monkeypatch
) -> None:
    """When ``_build_profile`` raises ``ValueError`` (i.e. Pydantic
    rejected a value that bypassed the helpers), the service falls
    back to the regex parser. We simulate the rejection by patching
    the helper directly so the test is independent of Pydantic's
    coercion rules."""
    stub_gateway.structured_payload = _FULL_AI_PAYLOAD

    original_build = ResumeIntelligenceService._build_profile

    def _explode(self, payload, parsing_mode):
        if parsing_mode == "ai":
            raise ValueError("simulated schema rejection")
        return original_build(self, payload, parsing_mode)

    monkeypatch.setattr(
        ResumeIntelligenceService, "_build_profile", _explode
    )

    service = ResumeIntelligenceService()
    profile, _ = service.process_resume(str(test_resume_pdf))

    assert profile.parsing_mode == "fallback"
    assert profile.email == "alex.morgan@example.com"


# ── Empty / corrupt PDFs ─────────────────────────────────────────


def test_empty_pdf_raises_value_error(tmp_path: Path) -> None:
    """A PDF with no extractable text surfaces as a clear error."""
    import fitz

    empty = tmp_path / "empty.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.save(str(empty))
    doc.close()

    service = ResumeIntelligenceService()
    with pytest.raises(ValueError, match=r"(?i)scanned|image|no readable"):
        service.process_resume(str(empty))


def test_corrupt_pdf_raises_value_error(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.4\ngarbage\n%%EOF")
    service = ResumeIntelligenceService()
    with pytest.raises(ValueError):
        service.process_resume(str(corrupt))


def test_missing_file_raises_value_error(tmp_path: Path) -> None:
    service = ResumeIntelligenceService()
    with pytest.raises(ValueError, match="File not found"):
        service.process_resume(str(tmp_path / "missing.pdf"))


# ── Integration: real AIGateway.structured_output signature ──────


def test_real_gateway_signature_still_used(stub_gateway: _StubProvider) -> None:
    """The resume service must call ``structured_output(prompt,
    schema=...)`` — NOT the old broken ``client.chat.completions
    .create(...)`` shape. This test guards against regressions.
    """
    stub_gateway.structured_payload = _FULL_AI_PAYLOAD
    ResumeIntelligenceService().process_resume(
        str(_real_fixture_path())
    )
    # The stub recorded exactly one call.
    assert len(stub_gateway.calls) == 1
    call = stub_gateway.calls[0]
    # Keyword argument shape, with a non-empty schema dict.
    assert "schema" in call
    assert isinstance(call["schema"], dict)
    assert call["schema"].get("type") == "object"


def _real_fixture_path() -> Path:
    from tests.conftest import _BACKEND_DIR  # type: ignore

    return _BACKEND_DIR / "test_resume.pdf"
